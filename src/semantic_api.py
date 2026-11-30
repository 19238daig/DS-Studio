"""Typed semantic queries and workspace governance endpoints."""
from typing import Literal

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field

from src.schemas import TaskSpec
from src.semantic_catalog import metric_definitions
from src.semantic_governance import SemanticGovernance
from src.semantic_graph import browse_graph, report_impact, task_semantic_evidence
from src.semantic_query import SemanticQuery, compile_query
from src.storage import StoreError


class SemanticRunRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    query: SemanticQuery
    html_report: bool = False


class DocumentReference(BaseModel):
    model_config = ConfigDict(extra='forbid')
    metric_id: str = Field(max_length=80)
    file_id: str = Field(max_length=128)
    location: str = Field(max_length=160)


class ReleaseAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['assign', 'draft', 'approve', 'activate', 'revoke']
    release_id: str | None = Field(None, max_length=128)
    user_id: str | None = Field(None, max_length=128)
    review_role: Literal['business_owner', 'data_steward'] | None = None
    session_id: str | None = Field(None, max_length=128)
    document_references: list[DocumentReference] = Field(default_factory=list, max_length=12)


def register_semantics(app, store, services, prefix):
    @app.get(prefix + '/engineering/semantic/evaluations')
    def evaluations():
        SemanticGovernance(store).require_visible()
        runs = [task for task in store.list_tasks()
                if task.get('kind') == 'semantic_evaluation' and task['status'] == 'succeeded']
        return {'items': [result for task in reversed(runs[-10:])
                if (result := store.read_json(f"state/evaluations/{task['task_id']}.json"))]}

    @app.get(prefix + '/engineering/semantic/releases')
    def releases():
        return SemanticGovernance(store).overview()

    @app.post(prefix + '/engineering/semantic/releases')
    def release_action(request: ReleaseAction):
        return SemanticGovernance(store).change(**request.model_dump())

    @app.get(prefix + '/engineering/semantic/graph')
    def graph(focus: str | None = Query(None, max_length=200), depth: int = Query(1, ge=1, le=2),
              release_id: str | None = Query(None, max_length=128)):
        return browse_graph(store, focus, depth=depth, release_id=release_id)

    @app.get(prefix + '/sessions/{session_id}/semantic/impact')
    def impact(session_id: str, metric_id: str = Query(max_length=80),
               release_id: str | None = Query(None, max_length=128)):
        return report_impact(store, session_id, metric_id, release_id)

    @app.post(prefix + '/sessions/{session_id}/semantic/lineage/rebuild', status_code=202)
    def rebuild(session_id: str):
        from src.platform_db import actor_context
        SemanticGovernance(store).require_visible()
        if not (actor_context.get() or {}).get('platform_admin'):
            raise StoreError('重建血缘索引需要平台管理员权限。', 403, 'semantic_reviewer_required')
        with store.lock:
            store.get_session(session_id)
            queued = next((task for task in store.list_tasks() if task['session_id'] == session_id
                           and task.get('kind') == 'semantic_lineage' and task['status'] in {'queued', 'running'}), None)
            task = queued or store.create_task(TaskSpec(session_id=session_id, intent='semantic_lineage',
                request='后台重建报告血缘'), kind='semantic_lineage')
        return dict(task_id=task['task_id'], status=task['status'])

    @app.get(prefix + '/tasks/{task_id}/semantic-evidence')
    def semantic_evidence(task_id: str):
        return task_semantic_evidence(store, task_id)

    @app.post(prefix + '/sessions/{session_id}/semantic/query', status_code=202)
    def submit(session_id: str, request: SemanticRunRequest):
        if request.html_report and (len(request.query.dimensions) != 1
                or request.query.order_by not in request.query.metric_ids or not request.query.descending
                or request.query.limit > 50):
            raise StoreError('排名报告需选一个维度、按选定指标降序，且最多显示 50 项。', 422, 'semantic_report_scope')
        with store.lock:
            store.get_session(session_id)
            governance = SemanticGovernance(store)
            governance.require_visible()
            compiled = compile_query(request.query, governance.active())
            sources, tables, _ = services.database_selection(['olist'], {'olist': compiled['tables']})
            title = '按标准口径' + ('生成排名报告' if request.html_report else '查询') + ' · ' + '、'.join(
                m['name'] for m in compiled['definitions'])
            spec = TaskSpec(session_id=session_id, request=title, intent='semantic_query',
                database_source_ids=sources, database_tables=tables,
                expected_outputs=['html'] if request.html_report else [],
                constraints={'semantic_request': request.model_dump(mode='json')})
            message = store.append_message(session_id, 'user', title, task_id=spec.task_id)
            task = store.create_task(spec, kind='semantic_query', message_id=message['message_id'])
        return dict(task_id=task['task_id'], status=task['status'])


def visible_metrics(store, query=''):
    governance = SemanticGovernance(store)
    scope = workspace_scope(store)
    if scope is not None and 'olist' not in scope['sources']:
        return []
    return metric_definitions(governance.active(), query)


def workspace_scope(store):
    from src.platform_db import workspace_context
    return (workspace_context.get() or {'sources': []}) if store.platform else None
