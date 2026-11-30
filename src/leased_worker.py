"""Independent coordinators; PostgreSQL owns claims, clocks and recovery."""
import multiprocessing
import signal
import time

from src.jobs import execute_task, redact_error, stop_task_containers
from src.leases import Lease, LeaseQueue
from src.schemas import new_id
from src.storage import StoreError, TERMINAL


class LeasedWorker:
    def __init__(self, store):
        self.store = store
        self.queue = LeaseQueue(store)
        self.owner = new_id()
        self.active = {}
        self.stopping = False
        self.last_heartbeat = 0.0

    def capacity(self):
        requested = self.store.settings.worker_concurrency
        if requested > 1:
            try:
                import psutil
                if psutil.virtual_memory().available < self.store.settings.worker_memory_reserve_mb*1024**2:
                    return 1
            except (ImportError, OSError):
                return 1
        return requested

    def _kill(self, entry):
        child = entry['child']
        if child.is_alive():
            child.terminate()
            child.join(3)
        if child.is_alive():
            child.kill()
            child.join(3)
        child.join(1)
        lease = entry['lease']
        stop_task_containers(lease.task_id, lease.token)

    def cycle(self, runner=None):
        changed = False
        for tid, entry in list(self.active.items()):
            child, lease = entry['child'], entry['lease']
            try:
                record, timed_out = self.queue.control(tid)
            except StoreError:
                self._kill(entry)
                del self.active[tid]
                continue
            if self.stopping or record['cancel_requested'] or timed_out:
                self._kill(entry)
                status = 'cancelled' if record['cancel_requested'] else 'failed' if timed_out else 'interrupted'
                self.queue.finish(lease, status, 'Task timed out' if timed_out else 'Execution stopped')
                del self.active[tid]
                changed = True
                continue
            if not child.is_alive():
                child.join(1)
                stop_task_containers(tid, lease.token)
                if record['status'] not in TERMINAL:
                    self.queue.finish(lease, 'failed', f'Execution process exited (code {child.exitcode})')
                else:
                    self.queue.finish(lease)
                from src.task_stream import best_effort_finish
                best_effort_finish(self.store, tid)
                del self.active[tid]
                changed = True
        interval = min(5, self.store.settings.worker_lease_seconds / 3)
        if time.monotonic()-self.last_heartbeat >= interval:
            for tid, entry in list(self.active.items()):
                if not self.queue.renew(entry['lease']):
                    self._kill(entry)
                    del self.active[tid]
            self.queue.heartbeat(self.owner, self.active, self.capacity())
            self.last_heartbeat = time.monotonic()
        if not self.stopping:
            while len(self.active) < self.capacity():
                record = self.queue.claim(self.owner)
                if record is None:
                    break
                lease = Lease.from_record(record)
                child = multiprocessing.get_context('spawn').Process(
                    target=execute_task, args=(lease.task_id, self.store.settings, runner, lease))
                try:
                    child.start()
                except Exception as exc:
                    self.queue.finish(lease, 'failed', redact_error(exc, self.store))
                    continue
                self.active[lease.task_id] = dict(lease=lease, child=child, started=time.monotonic())
                changed = True
        return bool(self.active) or changed

    def run_forever(self, runner=None):
        self.queue.verify_storage()
        def stop(*_):
            self.stopping = True
        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGTERM, stop)
        try:
            while not self.stopping or self.active:
                try:
                    self.cycle(runner)
                except Exception as exc:
                    import logging
                    logging.getLogger(__name__).warning('Leased coordinator cycle failed: %s', type(exc).__name__)
                    # A network partition must never grant fresh authority.
                    # Stop local children immediately; DB leases expire and
                    # another coordinator may take over using a higher token.
                    for entry in self.active.values():
                        self._kill(entry)
                    self.active.clear()
                    if self.stopping:
                        break
                    time.sleep(1)
                time.sleep(.2)
        finally:
            for entry in self.active.values():
                self._kill(entry)
            with self.store.platform.connection() as conn:
                conn.execute('DELETE FROM ds_platform.workers WHERE id=%s', (self.owner,))
