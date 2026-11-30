"""Read-only workflow inspection shared by HTTP and MCP; no Agent construction."""
from types import SimpleNamespace
from src.schemas import TaskSpec
from src.storage import StoreError
from .persistence import evidence


def task_workflow(store, task_id):
    record = store.get_task(task_id)
    store.get_session(record['session_id'])
    from src.platform_api import task_sources_visible
    if not task_sources_visible(record):
        raise StoreError('数据来源授权已撤销。', 403, 'source_not_granted')
    return record.get('workflow')


def task_evidence(store, task_id):
    from src.database import DatabaseService
    record = store.get_task(task_id)
    store.get_session(record['session_id'])
    from src.platform_api import task_sources_visible
    if not task_sources_visible(record):
        raise StoreError('数据来源授权已撤销。', 403, 'source_not_granted')
    task = TaskSpec.model_validate(record['spec'])
    database = DatabaseService(store)

    def authorize(aid):
        analysis = store.get_analysis(aid, task.session_id)
        if analysis.status != 'completed':
            raise StoreError('分析尚未完成。', 409, 'invalid_analysis')
        for ref in analysis.db_refs:
            database.authorize_snapshot(task, ref)
        for artifact_id in analysis.table_ids + analysis.chart_ids + analysis.script_ids:
            store.resolve_artifact(artifact_id)
        return analysis

    runtime = SimpleNamespace(task=task, store=store, authorize_analysis=authorize)
    ids = list(dict.fromkeys(aid for node in (record.get('workflow') or {}).get('nodes', {}).values()
        if node['status'] == 'succeeded' for aid in (node.get('result') or {}).get('analysis_ids', [])))
    return {'items': evidence(runtime, ids)}
