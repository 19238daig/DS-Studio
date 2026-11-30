"""PostgreSQL leases, execution fencing and durable budgets for shared-FS workers."""
from dataclasses import dataclass
import hashlib
import json
import secrets

from psycopg.types.json import Jsonb

from src.schemas import new_id, utcnow
from src.storage import StoreError, identifier


class LeaseLost(StoreError):
    def __init__(self):
        super().__init__('Execution lease expired or was replaced; publication rejected', 409, 'lease_lost')


@dataclass(frozen=True)
class Lease:
    task_id: str
    owner: str
    token: int

    @classmethod
    def from_record(cls, record):
        return cls(record['task_id'], record['lease_owner'], record['fencing_token'])


def assert_lease(store, lease, conn=None):
    if conn is None:
        with store.platform.connection() as current:
            return assert_lease(store, lease, current)
    row = conn.execute(
        "SELECT owner,token,state,lease_until>clock_timestamp() FROM ds_platform.task_leases "
        "WHERE task_id=%s FOR UPDATE", (lease.task_id,)).fetchone()
    if not row or row != (lease.owner, lease.token, 'active', True):
        raise LeaseLost()


class LeaseQueue:
    def __init__(self, store):
        if not store.platform or store.settings.worker_mode != 'leased':
            raise StoreError('Lease queue requires leased platform mode', 422)
        self.store = store
        self.ttl = store.settings.worker_lease_seconds

    def verify_storage(self):
        """A DB-bound random marker rejects accidentally separate local mounts."""
        store = self.store
        key = identifier(store.settings.cluster_storage_id)
        path = store.safe_path('state/shared-storage.json')
        with store.lock, store.platform.connection() as conn:
            rows = conn.execute('SELECT id,nonce FROM ds_platform.cluster_storage').fetchall()
            if rows and (len(rows) != 1 or rows[0][0] != key):
                raise StoreError('Database belongs to another shared storage identity', 409, 'storage_mismatch')
            if not rows:
                nonce = secrets.token_hex(32)
                store.write_json('state/shared-storage.json', dict(id=key, nonce=nonce))
                conn.execute('INSERT INTO ds_platform.cluster_storage VALUES (%s,%s)', (key, nonce))
            else:
                marker = store.read_json('state/shared-storage.json', {})
                if marker != dict(id=key, nonce=rows[0][1]):
                    raise StoreError('Shared storage marker is missing or differs from database', 409, 'storage_mismatch')
            if not path.is_file():
                raise StoreError('Shared storage marker is unavailable', 409, 'storage_mismatch')
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def _recover_budget(self, task_id):
        path = DurableBudget.path(task_id)
        budget = self.store.read_json(path)
        if budget:
            for estimate in budget['pending'].values():
                budget['accounted_tokens'] += estimate
                budget['unknown_usage_calls'] += 1
            budget['pending'] = {}
            self.store.write_json(path, budget)

    def claim(self, owner):
        owner = identifier(owner)
        store = self.store
        # Existing Store operations take this same transaction advisory lock.
        # It prevents API read/modify/write operations losing a simultaneous
        # claim. Expensive model/SQL/Python work never holds this lock.
        with store.lock, store.platform.connection() as conn:
            expired = conn.execute(
                "SELECT r.body FROM ds_platform.records r JOIN ds_platform.task_leases l "
                "ON r.path='state/tasks/'||l.task_id||'.json' "
                "WHERE r.body->>'status'='running' AND l.state='active' "
                "AND l.lease_until<=clock_timestamp() "
                "AND ((r.body->>'cancel_requested')::boolean OR l.attempts>=%s) "
                "FOR UPDATE OF r SKIP LOCKED", (store.settings.worker_max_attempts,)).fetchall()
            for (record,) in expired:
                status = 'cancelled' if record['cancel_requested'] else 'interrupted'
                store.update_task(record['task_id'], status=status, stage=status, finished_at=utcnow(),
                                  error='Lease recovery attempt limit reached' if status == 'interrupted' else None)
                store.finalize_profile_task(record['task_id'], status, 'Lease execution stopped')
                store.add_event(record['task_id'], status, '租约执行已结束')
                conn.execute("UPDATE ds_platform.task_leases SET state='finished' WHERE task_id=%s",
                             (record['task_id'],))
                self._recover_budget(record['task_id'])
            selected = conn.execute("""
                SELECT r.body,coalesce(l.token,0),coalesce(l.attempts,0)
                FROM ds_platform.records r
                LEFT JOIN ds_platform.task_leases l ON r.path='state/tasks/'||l.task_id||'.json'
                WHERE starts_with(r.path,'state/tasks/') AND r.body ? 'spec'
                  AND NOT coalesce((r.body->>'cancel_requested')::boolean,false)
                  AND (r.body->>'status'='queued' OR
                    (r.body->>'status'='running' AND l.state='active' AND l.lease_until<=clock_timestamp()))
                  AND NOT EXISTS (
                    SELECT 1 FROM ds_platform.records p WHERE starts_with(p.path,'state/tasks/')
                    AND p.body->>'session_id'=r.body->>'session_id'
                    AND p.body->>'status' IN ('queued','running')
                    AND (p.body->>'created_at',p.body->>'task_id')<(r.body->>'created_at',r.body->>'task_id'))
                  AND NOT EXISTS (
                    SELECT 1 FROM ds_platform.task_leases a JOIN ds_platform.records ar
                    ON ar.path='state/tasks/'||a.task_id||'.json'
                    WHERE a.session_id=r.body->>'session_id' AND a.state='active'
                      AND a.lease_until>clock_timestamp() AND ar.body->>'status'='running')
                ORDER BY r.body->>'created_at',r.body->>'task_id'
                LIMIT 1 FOR UPDATE OF r SKIP LOCKED
            """).fetchone()
            if not selected:
                return None
            record, previous_token, attempts = selected
            tid = record['task_id']
            token = previous_token + 1
            deadline = record.get('execution_deadline') or conn.execute(
                "SELECT clock_timestamp()+%s*interval '1 second'", (store.settings.task_timeout_seconds,)).fetchone()[0].isoformat()
            self._recover_budget(tid)
            until = conn.execute("""
                INSERT INTO ds_platform.task_leases(task_id,session_id,owner,token,lease_until,attempts,state)
                VALUES (%s,%s,%s,%s,clock_timestamp()+%s*interval '1 second',%s,'active')
                ON CONFLICT(task_id) DO UPDATE SET owner=excluded.owner,token=excluded.token,
                  lease_until=excluded.lease_until,attempts=excluded.attempts,state='active'
                RETURNING lease_until
            """, (tid, record['session_id'], owner, token, self.ttl, attempts + 1)).fetchone()[0]
            claimed = store.update_task(tid, status='running', stage='starting', owner=owner,
                lease_owner=owner, fencing_token=token, lease_until=until.isoformat(),
                execution_attempt=attempts + 1, execution_id=new_id(), child_pid=None,
                execution_deadline=deadline,
                started_at=record.get('started_at') or utcnow(), attempt_started_at=utcnow())
            store.add_event(tid, 'running', 'Worker 已领取有租约的任务',
                            lease_owner=owner, fencing_token=token, recovered=bool(attempts))
            return claimed

    def renew(self, lease):
        with self.store.lock, self.store.platform.connection() as conn:
            row = conn.execute("""
                UPDATE ds_platform.task_leases SET lease_until=clock_timestamp()+%s*interval '1 second'
                WHERE task_id=%s AND owner=%s AND token=%s AND state='active'
                  AND lease_until>clock_timestamp() RETURNING lease_until
            """, (self.ttl, lease.task_id, lease.owner, lease.token)).fetchone()
            if not row:
                return False
            self.store.update_task(lease.task_id, lease_until=row[0].isoformat())
            return True

    def control(self, task_id):
        with self.store.platform.connection() as conn:
            row = conn.execute("SELECT body,(body->>'execution_deadline')::timestamptz<=clock_timestamp() "
                               "FROM ds_platform.records WHERE path=%s",
                               ('state/tasks/' + identifier(task_id) + '.json',)).fetchone()
            if not row:
                raise StoreError('Task not found', 404)
            return row[0], bool(row[1])

    def finish(self, lease, status=None, error=None):
        with self.store.lock, self.store.platform.connection() as conn:
            try:
                assert_lease(self.store, lease, conn)
            except LeaseLost:
                return False
            if status:
                self.store.update_task(lease.task_id, status=status, stage=status, error=error, finished_at=utcnow())
                self.store.finalize_profile_task(lease.task_id, status, error)
                self.store.add_event(lease.task_id, status, error or '执行结束',
                                     fencing_token=lease.token, lease_owner=lease.owner)
            conn.execute("UPDATE ds_platform.task_leases SET state='finished',lease_until=clock_timestamp() "
                         "WHERE task_id=%s", (lease.task_id,))
            self._recover_budget(lease.task_id)
            return True

    def heartbeat(self, owner, tasks, capacity):
        from src.build_info import source_fingerprint
        import os, socket
        body = dict(owner=owner, host=socket.gethostname(), pid=os.getpid(), task_ids=list(tasks),
                    capacity=capacity, mode='leased', implementation_sha256=source_fingerprint())
        with self.store.platform.connection() as conn:
            conn.execute("INSERT INTO ds_platform.workers(id,body) VALUES (%s,%s) ON CONFLICT(id) "
                         "DO UPDATE SET body=excluded.body,heartbeat_at=clock_timestamp()", (owner, Jsonb(body)))


class DurableBudget:
    """Reservations survive process death; unfinished calls retain their estimates."""
    def __init__(self, store, task_id, parent=None):
        self.store, self.task_id = store, identifier(task_id)
        self.parent = parent
        self.parent_reservations = {}
        s = store.settings
        self.limits = dict(token_budget=s.workflow_token_budget, max_model_calls=s.workflow_max_model_calls,
                           max_tool_calls=s.max_tool_calls)

    @staticmethod
    def path(task_id):
        return 'state/indexes/task_budgets/' + identifier(task_id) + '.json'

    def _load(self):
        data = self.store.read_json(self.path(self.task_id))
        if data is None:
            data = dict(model_calls=0, accounted_tokens=0, tool_calls=0, unknown_usage_calls=0,
                        pending={}, **self.limits)
        # Changing settings across owners can tighten, never raise, a live budget.
        for key, value in self.limits.items():
            data[key] = min(data[key], value)
        return data

    def _save(self, data):
        self.store.write_json(self.path(self.task_id), data)

    def reserve(self, estimate):
        from src.agent_support import BudgetExceeded
        if not isinstance(estimate, int) or estimate < 0:
            raise ValueError('Invalid reservation')
        with self.store.lock:
            data = self._load()
            if (data['model_calls'] >= data['max_model_calls'] or
                    data['accounted_tokens'] + sum(data['pending'].values()) + estimate > data['token_budget']):
                raise BudgetExceeded('持久工作流模型或 Token 预算已达到上限。')
            key = new_id()
            if self.parent:
                self.parent_reservations[key] = self.parent.reserve(estimate)
            data['model_calls'] += 1
            data['pending'][key] = estimate
            self._save(data)
            return key

    def settle(self, reservation, usage):
        with self.store.lock:
            data = self._load()
            if reservation not in data['pending']:
                raise LeaseLost()
            estimate = data['pending'].pop(reservation)
            if self.parent:
                self.parent.settle(self.parent_reservations.pop(reservation), usage)
            data['accounted_tokens'] += estimate if usage is None else max(0, usage)
            data['unknown_usage_calls'] += int(usage is None)
            self._save(data)

    def tool(self):
        from src.agent_support import BudgetExceeded
        with self.store.lock:
            data = self._load()
            if data['tool_calls'] >= data['max_tool_calls']:
                raise BudgetExceeded('持久工作流工具预算已达到上限。')
            if self.parent:
                self.parent.tool()
            data['tool_calls'] += 1
            self._save(data)

    def snapshot(self):
        with self.store.lock:
            data = self._load()
            return {key: value for key, value in data.items() if key != 'pending'} | dict(
                reserved_tokens=sum(data['pending'].values()), accounting='durable_actual_or_conservative_estimate')


def worker_status(store):
    """Use database time for cross-host readiness; old single-worker files remain supported."""
    if getattr(store.settings, 'worker_mode', 'single') != 'leased':
        import time
        row = store.read_json('state/worker.json', {})
        return {**row, 'ready': time.time()-row.get('heartbeat_epoch', 0)<15,
                'capacity': row.get('capacity', 0), 'workers': [row] if row else []}
    with store.platform.connection() as conn:
        rows = [r[0] for r in conn.execute(
            "SELECT body FROM ds_platform.workers WHERE heartbeat_at>clock_timestamp()-interval '15 seconds' ORDER BY id")]
    return dict(ready=bool(rows), capacity=sum(r['capacity'] for r in rows), workers=rows,
                mode='leased', task_ids=[tid for r in rows for tid in r['task_ids']])
