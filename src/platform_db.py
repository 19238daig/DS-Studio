"""PostgreSQL platform metadata, transactions, identities and workspace grants.

Business data remains on its separate read-only connection. Binary artifacts
and replay journals remain on the shared workspace filesystem.
"""
from __future__ import annotations
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import hmac
import json
import secrets
import threading
import time
import queue
import os

import psycopg
from psycopg.types.json import Jsonb

workspace_context = ContextVar('ds_workspace', default=None)
actor_context = ContextVar('ds_actor', default=None)
def record_visible(record, scope):
    if scope is None:
        return True  # internal queue maintenance outside a user/workspace request
    owner = record.get('private_owner')
    return record.get('workspace_id', 'default') == scope['id'] and (
        not owner or owner == (actor_context.get() or {}).get('id'))


_POOLS = {}
_POOL_LOCK = threading.Lock()

MIGRATION = """
CREATE SCHEMA IF NOT EXISTS ds_platform;
CREATE TABLE IF NOT EXISTS ds_platform.migrations(version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ds_platform.records(path text PRIMARY KEY, body jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS records_task_status ON ds_platform.records((body->>'status')) WHERE path LIKE 'state/tasks/%';
CREATE INDEX IF NOT EXISTS records_workspace ON ds_platform.records((body->>'workspace_id'));
CREATE TABLE IF NOT EXISTS ds_platform.users(id text PRIMARY KEY, username text UNIQUE NOT NULL, password_hash text NOT NULL,
  platform_admin boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ds_platform.workspaces(id text PRIMARY KEY, name text NOT NULL, sources jsonb NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS ds_platform.memberships(workspace_id text REFERENCES ds_platform.workspaces(id),
  user_id text REFERENCES ds_platform.users(id), role text NOT NULL CHECK(role IN ('owner','analyst','viewer')), PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS ds_platform.auth_sessions(token_hash text PRIMARY KEY,user_id text REFERENCES ds_platform.users(id),
  expires_at timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ds_platform.login_attempts(key text PRIMARY KEY, count integer NOT NULL, window_start timestamptz NOT NULL DEFAULT now());
INSERT INTO ds_platform.migrations(version) VALUES (1) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS ds_platform.oauth_bindings(
  issuer text NOT NULL, subject text NOT NULL, workspace_id text REFERENCES ds_platform.workspaces(id),
  user_id text NOT NULL REFERENCES ds_platform.users(id),
  PRIMARY KEY(issuer,subject,workspace_id));
CREATE TABLE IF NOT EXISTS ds_platform.task_leases(
  task_id text PRIMARY KEY, session_id text NOT NULL, owner text NOT NULL,
  token bigint NOT NULL, lease_until timestamptz NOT NULL,
  attempts integer NOT NULL, state text NOT NULL DEFAULT 'active');
CREATE INDEX IF NOT EXISTS active_session_leases ON ds_platform.task_leases(session_id)
  WHERE state='active';
CREATE TABLE IF NOT EXISTS ds_platform.cluster_storage(
  id text PRIMARY KEY, nonce text NOT NULL);
CREATE TABLE IF NOT EXISTS ds_platform.workers(
  id text PRIMARY KEY, body jsonb NOT NULL, heartbeat_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS ds_platform.task_events(
  task_id text NOT NULL, seq bigint NOT NULL, body jsonb NOT NULL,
  PRIMARY KEY(task_id,seq));
INSERT INTO ds_platform.migrations(version) VALUES (2) ON CONFLICT DO NOTHING;
"""


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return salt + ':' + digest


def password_matches(password, encoded):
    try:
        salt = encoded.split(':')[0]
        return hmac.compare_digest(password_hash(password, salt), encoded)
    except (ValueError, TypeError):
        return False


class PlatformDB:
    def __init__(self, settings):
        self.settings = settings
        self.local = threading.local()
        key = (os.getpid(), settings.platform_db_host or settings.db_host,
               settings.platform_db_port or settings.db_port, settings.platform_db_name or settings.db_name,
               settings.platform_db_user, hashlib.sha256(settings.platform_db_password.get_secret_value().encode()).digest())
        with _POOL_LOCK:
            self.pool = _POOLS.setdefault(key, queue.LifoQueue(maxsize=4))

    def connect(self):
        s = self.settings
        return psycopg.connect(host=s.platform_db_host or s.db_host, port=s.platform_db_port or s.db_port,
            dbname=s.platform_db_name or s.db_name, user=s.platform_db_user,
            password=s.platform_db_password.get_secret_value(), connect_timeout=5,
            options='-c statement_timeout=10000 -c idle_in_transaction_session_timeout=30000')

    @contextmanager
    def connection(self):
        active = getattr(self.local, 'connection', None)
        if active is not None:
            yield active
        else:
            conn = self.take()
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                self.give(conn)

    def take(self):
        try:
            conn = self.pool.get_nowait()
            return conn if not conn.closed else self.connect()
        except queue.Empty:
            return self.connect()

    def give(self, conn):
        if conn.closed:
            return
        try:
            self.pool.put_nowait(conn)
        except queue.Full:
            conn.close()

    def read(self, path, default=None):
        with self.connection() as conn:
            row = conn.execute('SELECT body FROM ds_platform.records WHERE path=%s', (path,)).fetchone()
            return row[0] if row else default

    def write(self, path, data):
        with self.connection() as conn:
            conn.execute('INSERT INTO ds_platform.records(path,body) VALUES (%s,%s) ON CONFLICT(path) '
                         'DO UPDATE SET body=EXCLUDED.body,updated_at=now()', (path, Jsonb(data)))

    def delete(self, path):
        with self.connection() as conn:
            conn.execute('DELETE FROM ds_platform.records WHERE path=%s', (path,))

    def list(self, prefix):
        with self.connection() as conn:
            return [row[0] for row in conn.execute('SELECT body FROM ds_platform.records WHERE starts_with(path,%s)', (prefix,))]

    def user_for_token(self, token):
        if not token:
            return None
        with self.connection() as conn:
            row = conn.execute('SELECT u.id,u.username,u.platform_admin FROM ds_platform.auth_sessions s '
                'JOIN ds_platform.users u ON u.id=s.user_id WHERE token_hash=%s AND expires_at>now()',
                (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
            return dict(id=row[0], username=row[1], platform_admin=row[2]) if row else None

    def workspaces(self, user_id):
        with self.connection() as conn:
            return [dict(id=r[0],name=r[1],sources=r[2],role=r[3]) for r in conn.execute(
                'SELECT w.id,w.name,w.sources,m.role FROM ds_platform.workspaces w JOIN ds_platform.memberships m '
                'ON w.id=m.workspace_id WHERE m.user_id=%s ORDER BY w.id', (user_id,))]

    def login(self, username, password, remote):
        key = hashlib.sha256((remote + ':' + username.casefold()).encode()).hexdigest()
        with self.connection() as conn:
            attempt = conn.execute('INSERT INTO ds_platform.login_attempts(key,count) VALUES (%s,1) '
                'ON CONFLICT(key) DO UPDATE SET count=CASE WHEN login_attempts.window_start<now()-interval \'5 minutes\' '
                'THEN 1 ELSE login_attempts.count+1 END, window_start=CASE WHEN login_attempts.window_start<now()-interval \'5 minutes\' '
                'THEN now() ELSE login_attempts.window_start END RETURNING count', (key,)).fetchone()[0]
            if attempt > 10:
                return None
            row = conn.execute('SELECT id,password_hash FROM ds_platform.users WHERE username=%s', (username,)).fetchone()
            valid = password_matches(password, row[1] if row else '00' * 16 + ':' + '00' * 64)
            if not row or not valid:
                return None
            token = secrets.token_urlsafe(32)
            conn.execute('DELETE FROM ds_platform.auth_sessions WHERE expires_at<now()')
            conn.execute('INSERT INTO ds_platform.auth_sessions(token_hash,user_id,expires_at) VALUES (%s,%s,now()+interval \'7 days\')',
                         (hashlib.sha256(token.encode()).hexdigest(), row[0]))
            conn.execute('DELETE FROM ds_platform.login_attempts WHERE key=%s', (key,))
            return token


class TransactionLock:
    """Reentrant PostgreSQL transaction lock for existing Store operations.

    Keeps multi-record submission/idempotency atomic across API processes.
    The existing single coordinator supervises local subprocesses; this does
    not imply arbitrary multi-host Worker support.
    """
    def __init__(self, database, key):
        self.db = database
        self.key = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big', signed=True)
        self.guard = threading.RLock()
        self.fence = None

    def __enter__(self):
        self.guard.acquire()
        depth = getattr(self.db.local, 'depth', 0)
        if depth == 0:
            try:
                conn = self.db.take()
                conn.execute('SET LOCAL lock_timeout=\'30s\'')
                conn.execute('SELECT pg_advisory_xact_lock(%s)', (self.key,))
                self.db.local.connection = conn
                self.db.local.failed = False
                if self.fence:
                    self.fence(conn)
            except BaseException:
                self.db.local.connection = None
                if 'conn' in locals():
                    conn.close()
                self.guard.release()
                raise
        self.db.local.depth = depth + 1
        return self

    def __exit__(self, exc_type, exc, tb):
        self.db.local.depth -= 1
        try:
            if self.db.local.depth == 0:
                conn = self.db.local.connection
                try:
                    conn.rollback() if exc_type is not None else conn.commit()
                except BaseException:
                    conn.close()
                    raise
                finally:
                    self.db.give(conn)
                    self.db.local.connection = None
        finally:
            self.guard.release()


def managed_record(path):
    path = str(path).replace('\\', '/')
    return path.endswith('.json') and (path.startswith(('state/sessions/', 'state/tasks/', 'state/indexes/',
        'state/evaluations/', 'memory/')) and '/agent_kb/' not in path)


def close_pools():
    with _POOL_LOCK:
        for pool in _POOLS.values():
            while True:
                try:
                    pool.get_nowait().close()
                except queue.Empty:
                    break
        _POOLS.clear()


__import__('atexit').register(close_pools)
