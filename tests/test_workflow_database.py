"""Seven real role adapters, actual isolated PostgreSQL/file tools, no paid LLM."""
from src.agents import run_task
from src.schemas import TaskSpec
from src.workflows.contracts import PlanSpec
from test_agents import ScriptedModel, call
from test_workflow_contracts import node
from test_database_core import db_setup, isolated_postgres


def test_all_seven_roles_deliver_a_report_using_real_isolated_data(db_setup):
    store, _, sid = db_setup
    store.settings.workflow_v2_enabled = True
    store.settings.model_streaming_enabled = False
    store.settings.workflow_token_budget = 2000000
    store.settings.workflow_max_model_calls = 30
    data = store.root / 'KB' / 'sales.csv'
    data.write_text('amount\n10\n20\n30\n', encoding='utf-8')
    fid = store.register_file(data, data.name, None, source='kb')['file_id']
    doc = store.root / 'KB' / 'definitions.md'
    doc.write_text('业务口径：订单数量按订单主键计数，文件均值按amount列计算。', encoding='utf-8')
    store.register_file(doc, doc.name, None, source='kb')
    task = TaskSpec(session_id=sid, request='结合业务口径，查询订单数并计算文件amount均值，生成HTML报告。',
                    file_ids=[fid], database_source_ids=['olist'], database_tables={'olist': ['olist.orders']},
                    expected_outputs=['html'])
    store.create_task(task)
    plan = PlanSpec(goal=task.request, nodes=[node('knowledge', 'retriever'),
        node('sql', 'sql_analyst', ['knowledge']), node('file'),
        node('verify', 'verifier', ['sql', 'file']), node('report', 'report_designer', ['verify'])])

    def finish_retrieval(messages):
        import json
        results = [m for m in messages if getattr(m, 'name', '') == 'kb_semantic_search']
        payload = json.loads(results[-1].content)
        assert payload['items']
        return call('finish_retrieval', {'chunk_ids': [payload['items'][0]['chunk_id']]}, 'citations')

    def make_report(_):
        return call('create_report', {'options': {'analysis_ids': list(store._index('analyses')),
            'title': '订单与文件指标报告', 'formats': ['html']}}, 'create')

    models = {
        'main': ScriptedModel(responses=[call('perform_task', {'kind': 'report', 'request': task.request})]),
        'planner': ScriptedModel(responses=[call('submit_plan', {'plan': plan.model_dump()})]),
        'retriever': ScriptedModel(responses=[call('kb_semantic_search', {'query': '业务口径订单数量amount均值'}), finish_retrieval]),
        'sql_analyst': ScriptedModel(responses=[call('run_sql', {'source_id': 'olist',
            'sql': 'SELECT count(*) AS order_count FROM olist.orders'}), call('finish_analysis', {})]),
        'analyst': ScriptedModel(responses=[call('analyze_dataset', {'file_id': fid, 'operation': 'aggregate',
            'aggregations': {'amount': 'mean'}}), call('finish_analysis', {})]),
        'verifier': ScriptedModel(responses=[call('read_workflow_evidence', {}),
            call('submit_verification', {'result': {'passed': True}})]),
        'report_designer': ScriptedModel(responses=[make_report]),
    }
    events = lambda k, message='', **kw: store.add_event(task.task_id, k, message, **kw)
    result = run_task(task, store, events, lambda: False, model_factory=lambda _, role: models[role])
    assert result['status'] == 'completed', result
    assert result['report_ids']
    assert all(model._index > 0 for model in models.values())
    ledger = store.get_task(task.task_id)['workflow']
    assert ledger['status'] == 'succeeded'
    assert len(ledger['nodes']['knowledge']['result']['references']) == 1
    metrics = [store.get_analysis(aid, sid).metrics for aid in result['analysis_ids']]
    assert any(m.get('order_count') == 2 for m in metrics)
    assert any(m.get('amount_mean') == 20 for m in metrics)
    raw = store.resolve_artifact(result['report_ids'][0]).read_text(encoding='utf-8')
    assert '订单与文件指标报告' in raw
    from src.workflows.inspection import task_evidence
    items = task_evidence(store, task.task_id)['items']
    assert any(item['queries'] and 'count(*)' in item['queries'][0]['sql'] for item in items)
