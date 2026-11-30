"""Real disposable PostgreSQL, competing coordinators and orphan late writes."""
from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing
from pathlib import Path
import time
from uuid import uuid4

import psycopg
import pytest

from src.config import ROOT, Settings
from src.eval_database import synthetic_postgres
from src.jobs import execute_task
from src.leases import DurableBudget, Lease, LeaseLost, LeaseQueue
from src.platform_db import MIGRATION
from src.schemas import TaskSpec
from src.storage import Store, StoreError


@pytest.fixture(scope='module')
def lease_database():
    with synthetic_postgres(ROOT / '.runtime' / ('lease-tests-' + uuid4().hex)) as (_, cfg):
        with psycopg.connect(**cfg) as conn:
            conn.execute(MIGRATION)
            conn.execute("INSERT INTO ds_platform.workspaces VALUES ('default','Synthetic lease test','[]')")
        yield cfg


@pytest.fixture
def leased(tmp_path, lease_database):
    with psycopg.connect(**lease_database) as conn:
        conn.execute('TRUNCATE ds_platform.records,ds_platform.task_leases,ds_platform.task_events,'
                     'ds_platform.workers,ds_platform.cluster_storage')
    cfg = lease_database
    settings = Settings(workspace=tmp_path, platform_enabled=True, platform_db_host=cfg['host'],
        platform_db_port=cfg['port'], platform_db_name=cfg['dbname'], platform_db_user=cfg['user'],
        worker_mode='leased', worker_lease_seconds=6, cluster_storage_id='synthetic-lease-tests',
        workflow_checkpoint_backend='postgres', workflow_token_budget=1000, workflow_max_model_calls=4,
        max_tool_calls=4, perf_trace_enabled=False, sse_stream_enabled=True)
    store = Store(settings)
    LeaseQueue(store).verify_storage()
    return store


def queued(store, sid=None, request='synthetic'):
    sid = sid or store.new_session()['session_id']
    return store.create_task(TaskSpec(session_id=sid, request=request), kind='message')


def expired(store, task_id):
    with store.platform.connection() as conn:
        conn.execute("UPDATE ds_platform.task_leases SET lease_until=clock_timestamp()-interval '1 second' WHERE task_id=%s",
                     (task_id,))


def bound(store, record):
    child = Store(store.settings)
    child.lease = Lease.from_record(record)
    return child


def test_two_claimants_are_atomic_and_same_session_keeps_fifo(leased):
    first = queued(leased)
    second = queued(leased, first['session_id'])
    other = queued(leased)
    with ThreadPoolExecutor(max_workers=2) as pool:
        records = list(pool.map(lambda owner: LeaseQueue(Store(leased.settings)).claim(owner), ['worker-a', 'worker-b']))
    assert {r['task_id'] for r in records} == {first['task_id'], other['task_id']}
    assert LeaseQueue(leased).claim('worker-c') is None
    winner = next(r for r in records if r['task_id'] == first['task_id'])
    assert LeaseQueue(leased).finish(Lease.from_record(winner), 'succeeded')
    assert LeaseQueue(leased).claim('worker-c')['task_id'] == second['task_id']


def test_reclaim_fences_metadata_events_messages_and_artifact_registration(leased):
    task = queued(leased)
    queue = LeaseQueue(leased)
    old = queue.claim('old')
    stale = bound(leased, old)
    spec = TaskSpec.model_validate(task['spec'])
    old_path = stale.task_output_directory(spec) / 'late.txt'
    old_path.parent.mkdir(parents=True)
    expired(leased, task['task_id'])
    current = queue.claim('new')
    assert current['fencing_token'] == old['fencing_token'] + 1
    live = bound(leased, current)
    new_path = live.task_output_directory(spec) / 'verified.txt'
    assert new_path.parent != old_path.parent
    old_path.write_text('untrusted late output')
    new_path.parent.mkdir(parents=True)
    new_path.write_text('verified current output')
    operations = [
        lambda: stale.update_task(task['task_id'], final_response='late'),
        lambda: stale.add_event(task['task_id'], 'late'),
        lambda: stale.append_message(task['session_id'], 'assistant', 'late'),
        lambda: stale.register_artifact(old_path, task['task_id'], task['session_id'], 'text'),
        lambda: stale.write_json('memory/analyst/entries.json', [{'content': 'late'}]),
    ]
    for operation in operations:
        with pytest.raises(LeaseLost):
            operation()
    artifact = live.register_artifact(new_path, task['task_id'], task['session_id'], 'text')
    assert live.resolve_artifact(artifact.artifact_id).read_text() == 'verified current output'
    assert not queue.renew(Lease.from_record(old))
    assert not queue.finish(Lease.from_record(old), 'failed')
    assert leased.get_task(task['task_id'])['lease_owner'] == 'new'
    assert not any(e['type'] == 'late' for e in leased.list_events(task['task_id']))


def test_pending_budget_survives_death_and_old_settlement_cannot_release_it(leased):
    from src.agent_support import BudgetExceeded
    task = queued(leased)
    queue = LeaseQueue(leased)
    first = queue.claim('first')
    old = DurableBudget(bound(leased, first), task['task_id'])
    reservation = old.reserve(600)
    old.tool()
    expired(leased, task['task_id'])
    second = queue.claim('second')
    budget = DurableBudget(bound(leased, second), task['task_id'])
    snapshot = budget.snapshot()
    assert snapshot['accounted_tokens'] == 600 and snapshot['reserved_tokens'] == 0
    assert snapshot['unknown_usage_calls'] == 1 and snapshot['model_calls'] == 1
    assert snapshot['tool_calls'] == 1
    with pytest.raises(BudgetExceeded):
        budget.reserve(401)
    with pytest.raises(LeaseLost):
        old.settle(reservation, 1)
    budget.settle(budget.reserve(400), 80)
    assert budget.snapshot()['accounted_tokens'] == 680


def test_external_experiment_budget_still_limits_a_leased_task(leased):
    from src.agent_support import BudgetExceeded
    from src.workflows.budget import WorkflowBudget
    task = queued(leased)
    record = LeaseQueue(leased).claim('external-budget')
    parent = WorkflowBudget(2, 100, 4)
    budget = DurableBudget(bound(leased, record), task['task_id'], parent=parent)
    token = budget.reserve(80)
    with pytest.raises(BudgetExceeded):
        budget.reserve(30)
    budget.settle(token, 50)
    assert parent.snapshot()['accounted_tokens'] == budget.snapshot()['accounted_tokens'] == 50
    assert budget.snapshot()['model_calls'] == 1


def test_events_are_transactional_and_sequences_unique_across_connections(leased):
    task = queued(leased)
    record = LeaseQueue(leased).claim('events')
    def append(number):
        return bound(leased, record).add_event(task['task_id'], 'parallel', number=number)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(append, range(20)))
    events = leased.list_events(task['task_id'])
    assert [e['seq'] for e in events] == list(range(1, 23))
    assert all(e.get('fencing_token') == 1 for e in events if e['type'] == 'parallel')
    assert not leased.safe_path(f"state/tasks/{task['task_id']}.events.jsonl").exists()


def test_storage_identity_rejects_an_independent_mount(leased, tmp_path):
    detached = Store(leased.settings.model_copy(update=dict(workspace=tmp_path / 'detached')))
    with pytest.raises(StoreError, match='storage marker'):
        LeaseQueue(detached).verify_storage()
    assert LeaseQueue(Store(leased.settings)).verify_storage()


def test_derived_local_cache_is_isolated_between_databases_with_the_same_storage_id(leased, tmp_path):
    original = leased.cache_path('vector_index.sqlite')
    alias = Store(leased.settings.model_copy(update=dict(workspace=tmp_path/'alternate-mount')))
    other = Store(leased.settings.model_copy(update=dict(platform_db_port=leased.settings.platform_db_port+1)))
    assert alias.cache_path('vector_index.sqlite') == original
    assert other.cache_path('vector_index.sqlite') != original
    assert not original.is_relative_to(leased.root)


def test_old_execution_experience_cannot_promote_after_same_task_is_reclaimed(leased):
    from src.memory import MemoryService
    task = queued(leased)
    first = LeaseQueue(leased).claim('memory-first')
    old_store = bound(leased, first)
    old = MemoryService(old_store)
    candidate = old.propose('analyst', 'Unverified old execution experience', task['task_id'], kind='experience')
    assert candidate['source_execution_token'] == 1
    expired(leased, task['task_id'])
    second = LeaseQueue(leased).claim('memory-second')
    current = MemoryService(bound(leased, second))
    current.finalize(task['task_id'], success=True, verified=True)
    replaced = next(e for e in current.list('analyst') if e['memory_id'] == candidate['memory_id'])
    assert replaced['status'] == 'expired' and replaced['invalidation_reason'] == 'source_execution_replaced'
    fresh = current.propose('analyst', 'Verified current execution experience', task['task_id'], kind='experience')
    current.finalize(task['task_id'], success=True, verified=True)
    assert current.search('analyst', 'execution')[0]['memory_id'] == fresh['memory_id']
    with pytest.raises(LeaseLost):
        old.finalize(task['task_id'], success=True, verified=True)


def test_native_graph_checkpoints_are_fenced_and_completed_nodes_reused(leased):
    from scripts.setup_checkpoints import setup
    from src.agents import TaskRuntime
    from src.data import DataService
    from src.workflows.checkpoints import open_saver
    from src.workflows.contracts import PlanSpec, NodeResult, VerificationResult
    from src.workflows.scheduler import WorkflowScheduler
    from test_workflow_contracts import node
    setup(leased.settings, admin=False)
    sid = leased.new_session()['session_id']
    source = leased.root / 'input' / sid / 'synthetic.csv'
    source.parent.mkdir()
    source.write_text('value\n1\n3\n5\n', encoding='utf-8')
    file = leased.register_file(source, source.name, sid)
    spec = TaskSpec(session_id=sid, request='mean', file_ids=[file['file_id']])
    leased.create_task(spec)
    first = LeaseQueue(leased).claim('native-first')
    old = bound(leased, first)
    result = DataService(old).analyze(spec, file['file_id'], 'aggregate', aggregations={'value': ['mean']})
    runtime = TaskRuntime(spec, old, lambda *a, **k: None, lambda: False)
    runtime.workflow_budget = DurableBudget(old, spec.task_id)
    plan = PlanSpec(goal='native fenced', nodes=[node('a'), node('v', 'verifier', ['a'])])
    runner = lambda n,*_: NodeResult(analysis_ids=[result.analysis_id]) if n.role=='analyst' else NodeResult(verification=VerificationResult(passed=True))
    ledger = WorkflowScheduler(runtime, plan, runner).run()
    expired(leased, spec.task_id)
    second = LeaseQueue(leased).claim('native-second')
    live = bound(leased, second)
    recovered = TaskRuntime(spec, live, lambda *a, **k: None, lambda: False)
    recovered.workflow_budget = DurableBudget(live, spec.task_id)
    current = WorkflowScheduler(recovered, plan, runner).run()
    assert current['nodes']['a']['reused_from'] == spec.task_id
    assert current['checkpoint_thread'] != ledger['checkpoint_thread']
    with open_saver(runtime) as saver:
        config = {'configurable': {'thread_id': ledger['checkpoint_thread']}}
        saved = saver.get_tuple(config)
        assert saved is not None
        with pytest.raises(LeaseLost):
            saver.put(config, saved.checkpoint, saved.metadata, {})


def test_restore_keeps_events_and_clears_all_execution_authority(leased, tmp_path, monkeypatch):
    from scripts import backup_platform as backup
    import sys
    task = queued(leased)
    LeaseQueue(leased).claim('backup-owner')
    before = leased.list_events(task['task_id'])
    monkeypatch.setattr(backup, 'Store', lambda: leased)
    path = tmp_path / 'private-snapshot.json'
    monkeypatch.setattr(sys, 'argv', ['backup_platform.py', '--output', str(path)])
    backup.main()
    monkeypatch.setattr(sys, 'argv', ['backup_platform.py', '--restore', str(path), '--confirm-replace-platform-metadata'])
    with pytest.raises(SystemExit, match='execution leases'):
        backup.main()
    expired(leased, task['task_id'])
    backup.main()
    assert leased.list_events(task['task_id']) == before
    assert leased.get_task(task['task_id'])['status'] == 'interrupted'
    with leased.platform.connection() as conn:
        assert conn.execute('SELECT count(*) FROM ds_platform.task_leases').fetchone()[0] == 0
    assert LeaseQueue(leased).verify_storage()


def test_database_clock_deadline_and_api_readiness(leased):
    from src.leases import worker_status
    from src.api import create_app
    from fastapi.testclient import TestClient
    task = queued(leased)
    queue = LeaseQueue(leased)
    record = queue.claim('clock')
    assert record['execution_deadline']
    assert not queue.control(task['task_id'])[1]
    with leased.platform.connection() as conn:
        from psycopg.types.json import Jsonb
        current = leased.get_task(task['task_id'])
        current['execution_deadline'] = '2000-01-01T00:00:00+00:00'
        conn.execute('UPDATE ds_platform.records SET body=%s WHERE path=%s',
                     (Jsonb(current), 'state/tasks/' + task['task_id'] + '.json'))
    assert queue.control(task['task_id'])[1]
    assert not worker_status(leased)['ready']
    queue.heartbeat('clock', [task['task_id']], 1)
    assert worker_status(leased)['ready']
    with TestClient(create_app(leased.settings)) as client:
        response = client.get('/api/v1/health')
        assert response.status_code == 200
        assert response.json()['worker']['mode'] == 'leased'
        assert response.json()['worker']['task_ids'] == [task['task_id']]


@pytest.mark.parametrize('cancel', [True, False])
def test_expired_cancellation_or_attempt_limit_releases_session(leased, cancel):
    leased.settings.worker_max_attempts = 1
    first = queued(leased)
    successor = queued(leased, first['session_id'])
    LeaseQueue(leased).claim('first')
    if cancel:
        leased.update_task(first['task_id'], cancel_requested=True)
    expired(leased, first['task_id'])
    assert LeaseQueue(leased).claim('second')['task_id'] == successor['task_id']
    assert leased.get_task(first['task_id'])['status'] == ('cancelled' if cancel else 'interrupted')


def gated_runner(task, store, event, cancelled):
    directory = store.safe_path('state/test-gates')
    directory.mkdir(exist_ok=True)
    token = store.lease.token
    if task.request == 'gate' and token == 1:
        import os, psutil
        (directory / 'old-child.json').write_text(json.dumps(dict(pid=os.getpid(), created=psutil.Process().create_time())))
        deadline = time.monotonic()+45
        while not (directory / 'release').exists():
            if time.monotonic() > deadline:
                raise TimeoutError('Test gate expired')
            time.sleep(.1)
        try:
            event('late_forbidden', 'late old execution')
        except LeaseLost:
            (directory / 'late-rejected').write_text('fenced')
            raise
    event('synthetic_done', 'deterministic test execution')
    return dict(final_response=f'accepted:{task.request}:token:{token}')


def coordinator(settings):
    from src.leased_worker import LeasedWorker
    LeasedWorker(Store(settings)).run_forever(gated_runner)


def wait_for(predicate, timeout=25):
    deadline = time.monotonic()+timeout
    while time.monotonic()<deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.15)
    raise AssertionError('Timed out waiting for isolated worker evidence')


def test_two_real_worker_processes_recover_a_killed_owner_and_fence_orphan(leased):
    first = queued(leased, request='gate')
    second = queued(leased, first['session_id'], request='same-session-successor')
    other = queued(leased, request='independent-session')
    context = multiprocessing.get_context('spawn')
    processes = []
    gate = leased.safe_path('state/test-gates')
    try:
        a = context.Process(target=coordinator, args=(leased.settings,))
        a.start(); processes.append(a)
        wait_for(lambda: (gate / 'old-child.json').exists())
        b = context.Process(target=coordinator, args=(leased.settings,))
        b.start(); processes.append(b)
        wait_for(lambda: leased.get_task(other['task_id'])['status'] == 'succeeded')
        assert leased.get_task(second['task_id'])['status'] == 'queued'
        a.kill(); a.join(5)  # Deliberate hard death; old task child remains alive.
        wait_for(lambda: leased.get_task(first['task_id'])['status'] == 'succeeded', timeout=30)
        assert leased.get_task(first['task_id'])['fencing_token'] == 2
        (gate / 'release').touch()
        wait_for(lambda: (gate / 'late-rejected').exists())
        wait_for(lambda: leased.get_task(second['task_id'])['status'] == 'succeeded')
        messages = [m for m in leased.get_session(first['session_id'])['messages'] if m['role'] == 'assistant']
        assert len(messages) == 2
        assert messages[0]['content'] == 'accepted:gate:token:2'
        assert not any(e['type'] == 'late_forbidden' for e in leased.list_events(first['task_id']))
    finally:
        gate.mkdir(exist_ok=True)
        (gate / 'release').touch()
        for process in processes:
            if process.is_alive():
                process.terminate(); process.join(8)
            if process.is_alive():
                process.kill(); process.join(5)
        marker = gate / 'old-child.json'
        if marker.exists():
            import psutil
            info = json.loads(marker.read_text())
            try:
                process = psutil.Process(info['pid'])
                if abs(process.create_time()-info['created'])<.01:
                    process.terminate()
            except psutil.NoSuchProcess:
                pass
