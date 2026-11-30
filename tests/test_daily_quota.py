from concurrent.futures import ThreadPoolExecutor
from src.schemas import TaskSpec
from src.storage import StoreError
from test_storage import store


def test_daily_quota_is_atomic_across_concurrent_submissions(store):
    store.settings.workspace_daily_task_limit=1
    sid=store.new_session()['session_id']
    def submit(_):
        try: return store.create_task(TaskSpec(session_id=sid,request='synthetic quota'))['task_id']
        except StoreError as exc: return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(submit,range(2)))
    assert results.count('workspace_daily_quota')==1 and len(store.list_tasks())==1
    store.create_task(TaskSpec(session_id=sid,request='profile',intent='profile'),kind='profile')
