"""One-time additive platform migration; preserves legacy files and business tables.

Run only with API/Worker stopped. Credentials are written locally, never stdout.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from src.config import get_settings
from src.platform_db import MIGRATION, managed_record, password_hash


def main():
    settings = get_settings()
    root = settings.root
    runtime = root / '.runtime/project-upgrade-20261104'
    runtime.mkdir(parents=True, exist_ok=True)
    role = settings.platform_db_user or 'ds_platform_app'
    db_password = settings.platform_db_password.get_secret_value() or secrets.token_urlsafe(32)
    owner_password = secrets.token_urlsafe(24)
    migrated, snapshot = 0, []
    with psycopg.connect(host=settings.db_host, port=settings.db_port, dbname=settings.db_name,
        user=settings.db_admin_user, password=settings.db_admin_password.get_secret_value(), connect_timeout=5) as conn:
        conn.execute(MIGRATION)
        if not conn.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', (role,)).fetchone():
            conn.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT').format(
                sql.Identifier(role), sql.Literal(db_password)))
        conn.execute(sql.SQL('GRANT USAGE ON SCHEMA ds_platform TO {}').format(sql.Identifier(role)))
        conn.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA ds_platform TO {}').format(sql.Identifier(role)))
        conn.execute(sql.SQL('REVOKE ALL ON SCHEMA olist FROM {}').format(sql.Identifier(role)))
        conn.execute('INSERT INTO ds_platform.workspaces VALUES (\'default\',\'我的工作空间\',%s) ON CONFLICT DO NOTHING',
                     (Jsonb(['olist', 'sellers_restricted']),))
        owner = conn.execute('SELECT id FROM ds_platform.users WHERE username=\'dell\'').fetchone()
        if owner is None:
            owner = (secrets.token_hex(16),)
            conn.execute('INSERT INTO ds_platform.users(id,username,password_hash,platform_admin) VALUES (%s,\'dell\',%s,true)',
                         (owner[0], password_hash(owner_password)))
        else:
            owner_password = None
        conn.execute('INSERT INTO ds_platform.memberships VALUES (\'default\',%s,\'owner\') ON CONFLICT DO NOTHING', (owner[0],))
        for base in ('state/sessions', 'state/tasks', 'state/indexes', 'state/evaluations', 'memory'):
            for path in (root / base).rglob('*.json'):
                relative = path.relative_to(root).as_posix()
                if not managed_record(relative):
                    continue
                raw = path.read_bytes()
                data = json.loads(raw)
                if relative.startswith(('state/sessions/', 'state/tasks/')):
                    data.setdefault('workspace_id', 'default')
                if relative in {'memory/analyst/entries.json', 'memory/report_designer/entries.json'}:
                    relative = relative.replace('memory/', 'memory/workspaces/default/', 1)
                cursor = conn.execute('INSERT INTO ds_platform.records(path,body) VALUES (%s,%s) ON CONFLICT DO NOTHING',
                             (relative, Jsonb(data)))
                migrated += cursor.rowcount
                snapshot.append(dict(path=path.relative_to(root).as_posix(), sha256=hashlib.sha256(raw).hexdigest()))
        count = conn.execute('SELECT count(*) FROM ds_platform.records').fetchone()[0]
    # Verify least-privileged runtime connection before activating it.
    with psycopg.connect(host=settings.db_host, port=settings.db_port, dbname=settings.db_name,
                         user=role, password=db_password) as conn:
        assert conn.execute('SELECT count(*) FROM ds_platform.records').fetchone()[0] == count
        assert conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0] is False
        assert conn.execute("SELECT has_schema_privilege(current_user,'olist','USAGE')").fetchone()[0] is False
    env_path = root / '.env'
    original = env_path.read_text(encoding='utf-8-sig') if env_path.exists() else ''
    (runtime / 'env-before-platform.backup').write_text(original, encoding='utf-8')
    updates = dict(PLATFORM_ENABLED='true', PLATFORM_DB_USER=role, PLATFORM_DB_PASSWORD=db_password,
                   PLATFORM_DB_HOST=settings.db_host, PLATFORM_DB_PORT=str(settings.db_port), PLATFORM_DB_NAME=settings.db_name)
    lines = [line for line in original.splitlines() if line.partition('=')[0].strip().upper() not in updates]
    env_path.write_text('\n'.join(lines) + '\n' + '\n'.join(k + '=' + v for k,v in updates.items()) + '\n', encoding='utf-8')
    (runtime / 'migration-manifest.json').write_text(json.dumps(dict(imported=migrated,total=count,files=snapshot),indent=2),encoding='utf-8')
    if owner_password:
        credentials = runtime / 'local-owner-credentials.txt'
        credentials.write_text('DS Studio local owner\nUsername: dell\nPassword: ' + owner_password +
            '\nURL: http://127.0.0.1:8000\nDo not commit this file. Change the password after first login.\n', encoding='utf-8')
    print(f'Platform migrated: {migrated} new records; {count} total. Legacy files preserved.')
    print('Owner credentials: .runtime/project-upgrade-20261104/local-owner-credentials.txt')


if __name__ == '__main__':
    main()
