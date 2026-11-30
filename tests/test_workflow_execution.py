from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from threading import Barrier
from types import SimpleNamespace
import pytest

from src.agents import TaskRuntime, run_task
from src.config import Settings
from src.data import DataService
from src.schemas import TaskSpec
from src.storage import Store, StoreError
from src.workflows.budget import WorkflowBudget
from src.workflows.contracts import NodeResult, PlanSpec, VerificationResult, VerificationIssue
from src.workflows.scheduler import WorkflowScheduler
from src.workflows.runtime import isolated_runtime, perform_workflow
from test_agents import ScriptedModel, call
from test_workflow_contracts import node


@pytest.fixture
def runtime(tmp_path):
    store = Store(Settings(workspace=tmp_path, workflow_v2_enabled=True, model_streaming_enabled=False,
        workflow_token_budget=1000000, workflow_max_model_calls=30))
    sid = store.new_session()['session_id']
    path = tmp_path / 'KB' / 'sales.csv'
    path.write_text('amount\n10\n20\n30\n', encoding='utf-8')
    fid = store.register_file(path, path.name, None, source='kb')['file_id']
    task = TaskSpec(session_id=sid, request='计算所选数据amount均值并校验结果', file_ids=[fid])
    store.create_task(task)
    r = TaskRuntime(task, store, lambda kind, message='', **kw: store.add_event(task.task_id, kind, message, **kw), lambda: False)
    r.workflow_budget = WorkflowBudget(30, 1000000, 256)
    r.model_factory = lambda *_: None
    return r


def analysis(runtime):
    result = DataService(runtime.store).analyze(runtime.task, runtime.task.file_ids[0], 'aggregate',
        aggregations={'amount': ['mean']})
    return result.analysis_id


def test_budget_reservations_are_atomic_and_unknown_is_not_zero():
    b = WorkflowBudget(2, 100, 2)
    def reserve(_):
        try:
            return b.reserve(60)
        except RuntimeError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, [0, 1]))
    assert sorted(x for x in results if x is not None) == [60]
    b.settle(60, None)
    assert b.snapshot()['accounted_tokens'] == 60
    assert b.snapshot()['unknown_usage_calls'] == 1
    with pytest.raises(RuntimeError):
        b.reserve(60)


def test_provider_failover_cannot_bypass_call_budget(runtime):
    from src.agent_support import _model_call_with_retry
    from src.llm import FallbackModel, fallback_attempt_hook
    from test_llm_fallback import FakeChat
    runtime.workflow_budget = WorkflowBudget(1, 1000000, 10)
    request = SimpleNamespace(system_message='', messages=[], tools=[])
    primary, backup = FakeChat('primary', fail=True), FakeChat('backup')
    model = FallbackModel([primary, backup])
    with pytest.raises(RuntimeError, match='预算'):
        _model_call_with_retry(runtime, 'main', 'test-provider', lambda _: model.invoke('x'), request)
    assert primary.calls == 1 and backup.calls == 0
    assert fallback_attempt_hook.get() is None
    assert runtime.workflow_budget.snapshot()['unknown_usage_calls'] == 1


def test_independent_nodes_parallelize_with_separate_contexts(runtime):
    aid = analysis(runtime)
    barrier = Barrier(2)
    scope = ContextVar('test_scope', default='outside')
    scope.set('authorized')
    seen = []
    plan = PlanSpec(goal='x', nodes=[node('left'), node('right'), node('v', 'verifier', ['left', 'right'])])
    def run(n, inputs, feedback):
        if n.role == 'analyst':
            assert scope.get() == 'authorized'
            scope.set(n.node_id)
            barrier.wait(timeout=10)
            seen.append(scope.get())
            return NodeResult(analysis_ids=[aid])
        assert set(inputs) == {'left', 'right'}
        return NodeResult(verification=VerificationResult(passed=True))
    result = WorkflowScheduler(runtime, plan, run).run()
    assert result['status'] == 'succeeded'
    assert set(seen) == {'left', 'right'}
    assert scope.get() == 'authorized'


def test_repair_only_invalidates_affected_descendants(runtime):
    aid = analysis(runtime)
    calls = []
    plan = PlanSpec(goal='x', nodes=[node('a'), node('unrelated', 'retriever'),
        node('v', 'verifier', ['a', 'unrelated'])])
    def run(n, inputs, feedback):
        calls.append(n.node_id)
        if n.role == 'analyst':
            return NodeResult(analysis_ids=[aid])
        if n.role == 'retriever':
            return NodeResult()
        if calls.count('v') == 1:
            return NodeResult(verification=VerificationResult(passed=False,
                issues=[VerificationIssue(code='GRAIN_MISMATCH', message='Fix the aggregation', node_id='a')],
                repair_targets=['a']))
        return NodeResult(verification=VerificationResult(passed=True))
    result = WorkflowScheduler(runtime, plan, run).run()
    assert result['status'] == 'succeeded'
    assert calls.count('a') == calls.count('v') == 2
    assert calls.count('unrelated') == 1


def test_repeated_failed_verification_is_bounded(runtime):
    aid = analysis(runtime)
    plan = PlanSpec(goal='x', nodes=[node('a'), node('v', 'verifier', ['a'])])
    def run(n, *_):
        return NodeResult(analysis_ids=[aid]) if n.role == 'analyst' else NodeResult(
            verification=VerificationResult(passed=False,
                issues=[VerificationIssue(code='BAD_RESULT', message='Still incorrect')], repair_targets=['a']))
    with pytest.raises(StoreError, match='修复次数'):
        WorkflowScheduler(runtime, plan, run).run()
    assert runtime.store.get_task(runtime.task.task_id)['workflow']['status'] == 'failed'


def test_cancellation_persists_interruption_and_never_publishes(runtime):
    plan = PlanSpec(goal='x', nodes=[node('a'), node('v', 'verifier', ['a'])])
    runtime.cancel_check = lambda: True
    with pytest.raises(InterruptedError):
        WorkflowScheduler(runtime, plan, lambda *_: NodeResult()).run()
    assert runtime.store.get_task(runtime.task.task_id)['workflow']['status'] == 'interrupted'


def test_node_runtime_does_not_share_mutable_state(runtime):
    left = isolated_runtime(runtime, 'analyst')
    right = isolated_runtime(runtime, 'analyst')
    left.analyses.append('local-only')
    assert right.analyses == runtime.analyses == []
    assert left.workflow_budget is right.workflow_budget


def test_real_five_role_path_uses_registered_tools_and_verification(runtime):
    plan = PlanSpec(goal='Compute requested mean', nodes=[node('a'), node('v', 'verifier', ['a'])])
    fid = runtime.task.file_ids[0]
    models = {
        'main': ScriptedModel(responses=[call('perform_task', {'kind': 'analysis', 'request': runtime.task.request}),
            lambda _: call('finish_task', {'intent': 'analysis', 'metric_refs': [
                {'analysis_id': next(iter(runtime.store._index('analyses'))), 'metric_key': 'amount_mean'}]})]),
        'planner': ScriptedModel(responses=[call('submit_plan', {'plan': plan.model_dump()})]),
        'analyst': ScriptedModel(responses=[call('analyze_dataset', {'file_id': fid, 'operation': 'aggregate',
            'aggregations': {'amount': 'mean'}}), call('finish_analysis', {})]),
        'verifier': ScriptedModel(responses=[call('read_workflow_evidence', {}),
            call('submit_verification', {'result': {'passed': True}})]),
    }
    result = run_task(runtime.task, runtime.store, runtime.event, lambda: False,
                      model_factory=lambda _, role: models[role])
    assert result['status'] == 'completed', result
    assert '20' in result['final_response']
    ledger = runtime.store.get_task(runtime.task.task_id)['workflow']
    assert ledger['status'] == 'succeeded'
    assert ledger['budget']['model_calls'] >= 5
    assert set(ledger['nodes']) == {'a', 'v'}


def test_rule_failure_cannot_be_overridden_by_verifier(runtime, monkeypatch):
    from src.workflows.runtime import execute_node
    from src.workflows import runtime as module
    monkeypatch.setattr(module, 'check_evidence', lambda *_: VerificationResult(passed=False,
        issues=[VerificationIssue(code='INVALID_EVIDENCE', message='Hash mismatch')]))
    model = ScriptedModel(responses=[call('submit_verification', {'result': {'passed': True}})])
    runtime.model_factory = lambda *_: model
    with pytest.raises(AssertionError, match='Unexpected extra model call'):
        execute_node(runtime, node('v', 'verifier', ['a']), {'a': NodeResult()}, None)
    events = runtime.store.list_events(runtime.task.task_id)
    assert any(e.get('code') == 'hard_verification_failed' for e in events)


def test_linked_retry_reuses_only_verified_unchanged_nodes(runtime):
    from src.services import Services
    from src.workflows.runtime import isolated_runtime
    aid = analysis(runtime)
    plan = PlanSpec(goal='x', nodes=[node('a'), node('v', 'verifier', ['a'])])
    def fail(n, *_):
        if n.role == 'analyst':
            return NodeResult(analysis_ids=[aid])
        raise RuntimeError('simulated provider timeout')
    with pytest.raises(RuntimeError):
        WorkflowScheduler(runtime, plan, fail).run()
    runtime.store.update_task(runtime.task.task_id, status='failed')
    record = Services(runtime.store).retry(runtime.task.task_id, 'retry-key')
    task = TaskSpec.model_validate(record['spec'])
    child = TaskRuntime(task, runtime.store,
        lambda k, message='', **kw: runtime.store.add_event(task.task_id, k, message, **kw), lambda: False)
    child.workflow_budget = WorkflowBudget(30, 1000000, 256)
    seen = []
    def retry(n, *_):
        seen.append(n.node_id)
        return NodeResult(verification=VerificationResult(passed=True))
    resumed = WorkflowScheduler(child, plan, retry).run()
    assert seen == ['v']
    assert resumed['nodes']['a']['reused_from'] == runtime.task.task_id
    assert runtime.store.get_task(runtime.task.task_id)['workflow']['status'] == 'failed'


def test_changed_file_blocks_checkpoint_reuse(runtime):
    from src.services import Services
    aid = analysis(runtime)
    plan = PlanSpec(goal='x', nodes=[node('a'), node('v', 'verifier', ['a'])])
    def fail(n, *_):
        if n.role == 'analyst':
            return NodeResult(analysis_ids=[aid])
        raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError):
        WorkflowScheduler(runtime, plan, fail).run()
    runtime.store.update_task(runtime.task.task_id, status='failed')
    record = Services(runtime.store).retry(runtime.task.task_id, 'before-change')
    # Construct before tampering so the actual resume check, rather than
    # unrelated historical task initialization, is what rejects the input.
    child = TaskRuntime(TaskSpec.model_validate(record['spec']), runtime.store, lambda *_a, **_k: None, lambda: False)
    child.workflow_budget = WorkflowBudget(30, 1000000, 256)
    path = runtime.store.resolve_file(runtime.task.file_ids[0], runtime.task.session_id)
    path.write_text('amount\n999\n', encoding='utf-8')
    scheduler = WorkflowScheduler(child, plan, lambda *_: NodeResult())
    assert scheduler.ledger['nodes']['a']['status'] == 'pending'


def test_retriever_cannot_submit_invented_citations(runtime):
    from src.workflows.runtime import execute_node
    runtime.model_factory = lambda *_: ScriptedModel(responses=[
        call('finish_retrieval', {'chunk_ids': ['invented']})])
    with pytest.raises(AssertionError, match='Unexpected extra model call'):
        execute_node(runtime, node('kb', 'retriever'), {}, None)
    assert any(e.get('code') == 'invalid_reference' for e in runtime.store.list_events(runtime.task.task_id))


def test_new_analyst_has_no_sql_execution_tools(runtime):
    from src.agents import build_agents
    child = isolated_runtime(runtime, 'analyst')
    child.model_factory = lambda *_: ScriptedModel(responses=[])
    graph = build_agents(child, model_factory=child.model_factory)['analyst']
    # Inspect the actual compiled tool node, not just the advertised prompt.
    names = graph.get_graph().nodes['tools'].data.tools_by_name
    assert not {'run_sql', 'run_sql_batch', 'run_business_metric'} & names.keys()
