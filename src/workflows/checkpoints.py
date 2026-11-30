"""Official durable LangGraph savers; separate schema from business data."""
from contextlib import contextmanager
import hashlib
import sqlite3
from src.storage import StoreError


def thread_key(runtime, digest, parent=None):
    lease = getattr(runtime.store, 'lease', None)
    if lease:
        return hashlib.sha256(f'{runtime.task.task_id}:{digest}:{lease.token}'.encode()).hexdigest()
    session = runtime.store.get_session(runtime.task.session_id)
    if parent and parent.get('fingerprint') == digest and parent.get('checkpoint_thread'):
        return parent['checkpoint_thread']
    raw = '\0'.join([session.get('workspace_id', 'default'), runtime.task.session_id, runtime.task.task_id, digest])
    return hashlib.sha256(raw.encode()).hexdigest()


def postgres_connection(settings):
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(host=settings.platform_db_host or settings.db_host,
        port=settings.platform_db_port or settings.db_port,
        dbname=settings.platform_db_name or settings.db_name, user=settings.platform_db_user,
        password=settings.platform_db_password.get_secret_value(), autocommit=True,
        prepare_threshold=0, row_factory=dict_row,
        options='-c search_path=ds_checkpoints,pg_catalog -c statement_timeout=10000')


@contextmanager
def open_saver(runtime):
    backend = getattr(runtime.store.settings, 'workflow_checkpoint_backend', 'sqlite')
    if backend == 'off':
        yield None
        return
    if backend == 'postgres':
        from langgraph.checkpoint.postgres import PostgresSaver
        with postgres_connection(runtime.store.settings) as conn:
            if conn.execute("SELECT to_regclass('ds_checkpoints.checkpoints') AS relation").fetchone()['relation'] is None:
                raise StoreError('请先运行独立检查点迁移脚本。', 503, 'checkpointer_not_initialized')
            saver = PostgresSaver(conn)
            if runtime.store.lease:
                saver = fenced_saver(saver, runtime.store)
            yield saver
    else:
        from langgraph.checkpoint.sqlite import SqliteSaver
        path = runtime.store.safe_path('state/workflow-checkpoints.sqlite')
        with sqlite3.connect(path, check_same_thread=False) as conn:
            yield SqliteSaver(conn)


def fenced_saver(saver, store):
    """Fence every canonical saver write, including internal graph threads."""
    from langgraph.checkpoint.base import BaseCheckpointSaver

    class FencedSaver(BaseCheckpointSaver):
        def __init__(self):
            super().__init__(serde=saver.serde)

        def get_tuple(self, config):
            return saver.get_tuple(config)

        def list(self, config, **kwargs):
            return saver.list(config, **kwargs)

        def put(self, *args, **kwargs):
            with store.lock:
                return saver.put(*args, **kwargs)

        def put_writes(self, *args, **kwargs):
            with store.lock:
                return saver.put_writes(*args, **kwargs)

        def get_next_version(self, current, channel):
            return saver.get_next_version(current, channel)

    return FencedSaver()
