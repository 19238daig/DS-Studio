"""MCP stdio server exposing DS Studio capabilities to any MCP client.

Run with:  python -m src.mcp_server        (stdio transport; Claude Desktop /
Cursor / any MCP client launches it as a command)

Tools:
- list_sessions / list_files       — browse the local workspace
- dataset_profile                  — columns/dtypes/quality for one file
- query_metric                     — deterministic scalar aggregation (no model)
- search_memory                    — hybrid retrieval over agent memory
- run_analysis                     — full agent pipeline (uses the configured
  model service; synchronous, may take minutes)
"""
from __future__ import annotations

import json
from functools import wraps
from typing import Any
from pydantic import BaseModel

from mcp.server.fastmcp import FastMCP

from src.config import Settings, get_settings
from src.schemas import utcnow
from src.storage import Store


class WorkflowToolResponse(BaseModel):
    workflow: dict[str, Any] | None


class EvidenceToolResponse(BaseModel):
    items: list[dict[str, Any]]


def create_mcp_server(settings: Settings | None = None, *, remote: bool = False) -> FastMCP:
    settings = settings or get_settings()
    store = Store(settings)
    options = {}
    if remote:
        if not store.platform:
            raise ValueError('Remote MCP requires the account platform')
        from src.mcp_auth import JWTVerifier
        from mcp.server.auth.settings import AuthSettings
        from mcp.server.transport_security import TransportSecuritySettings
        from urllib.parse import urlsplit
        verifier = JWTVerifier(settings.mcp_issuer_url, settings.mcp_jwks_url, settings.mcp_resource_url)
        host = urlsplit(settings.mcp_resource_url).hostname
        options = dict(token_verifier=verifier, host=settings.mcp_host, port=settings.mcp_port,
            stateless_http=True, json_response=True,
            auth=AuthSettings(issuer_url=settings.mcp_issuer_url, resource_server_url=settings.mcp_resource_url,
                              required_scopes=['ds:read'], validate_token_resource=True),
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                allowed_hosts=[f'{host}:*', host, 'localhost:*', '127.0.0.1:*']))
    mcp = FastMCP('ds-studio', **options, instructions=(
        'DS Studio: local multi-agent data analysis workbench. Use query_metric '
        'for single scalar aggregations (deterministic, no model), run_analysis '
        'for multi-step analysis or reports (spawns the agent pipeline), and '
        'search_memory to recall verified task experience.'))

    def workspace_tool(*, structured_output=None):
        """Stdio inherits local OS trust; bind it to one explicit workspace."""
        def decorate(fn):
            @wraps(fn)
            def scoped(*args, **kwargs):
                if remote:
                    from src.mcp_auth import authorize_remote
                    from src.platform_db import actor_context, workspace_context
                    actor, scope = authorize_remote(store, settings, fn.__name__)
                    actor_token, scope_token = actor_context.set(actor), workspace_context.set(scope)
                    try:
                        return fn(*args, **kwargs)
                    finally:
                        workspace_context.reset(scope_token)
                        actor_context.reset(actor_token)
                if not store.platform:
                    return fn(*args, **kwargs)
                from src.platform_db import workspace_context
                with store.platform.connection() as conn:
                    row = conn.execute('SELECT id,name,sources FROM ds_platform.workspaces WHERE id=%s',
                                       (settings.mcp_workspace_id,)).fetchone()
                if row is None:
                    raise ValueError('Configured MCP workspace does not exist')
                token = workspace_context.set(dict(id=row[0],name=row[1],sources=row[2]))
                try:
                    return fn(*args, **kwargs)
                finally:
                    workspace_context.reset(token)
            return mcp.tool(structured_output=structured_output)(scoped)
        return decorate

    def _brief(session: dict) -> dict:
        return {'session_id': session['session_id'], 'title': session.get('title', ''),
                'created_at': session.get('created_at'), 'message_count': len(session.get('messages', [])),
                'task_count': len(session.get('tasks', []))}

    @workspace_tool()
    def list_sessions() -> str:
        """List recent conversations in the local workspace."""
        return json.dumps([_brief(s) for s in store.list_sessions()], ensure_ascii=False, indent=1)

    @workspace_tool()
    def list_files(session_id: str) -> str:
        """List files available to a conversation (uploads + knowledge base)."""
        items = store.list_files(session_id)
        return json.dumps([{'file_id': i['file_id'], 'name': i['name'], 'source': i['source'],
                            'profile_status': i.get('profile_status')} for i in items],
                          ensure_ascii=False, indent=1)

    @workspace_tool()
    def dataset_profile(session_id: str, file_id: str) -> str:
        """Column names, dtypes, row count and quality warnings for one file."""
        item = store.get_file(file_id, session_id)
        profiles = item.get('profiles') or ([item['profile']] if item.get('profile') else [])
        return json.dumps({'name': item['name'], 'tables': [
            {'table': p.get('sheet_or_table'), 'columns': p.get('columns')[:60],
             'dtypes': p.get('dtypes'), 'row_count': p.get('row_count'),
             'quality_warnings': p.get('quality_warnings', [])[:8]} for p in profiles]},
            ensure_ascii=False, indent=1)

    @workspace_tool()
    def query_metric(session_id: str, file_id: str, column: str, aggregation: str) -> str:
        """Deterministic scalar aggregation over one column (mean/median/sum/
        count/std/min/max/nunique). Runs without any model involvement."""
        from src.data import DataService
        from src.schemas import TaskSpec
        task = TaskSpec(session_id=session_id, request=f'{aggregation} {column}', file_ids=[file_id])
        with store.lock:
            store.create_task(task, kind='mcp_metric')
            store.update_task(task.task_id, status='running', started_at=utcnow())
        try:
            analysis = DataService(store).analyze(task, file_id, 'aggregate', aggregations={column: [aggregation]})
        except BaseException:
            store.update_task(task.task_id, status='failed', finished_at=utcnow(), error='MCP metric execution failed')
            raise
        store.update_task(task.task_id, status='succeeded', stage='completed', finished_at=utcnow(),
                          result={'analysis_ids': [analysis.analysis_id],
                                  'final_response': f'{column} {aggregation} 完成。'})
        value = analysis.metrics.get(f'{column}_{aggregation}')
        return json.dumps({'metric_key': f'{column}_{aggregation}', 'value': value,
                           'definitions': analysis.metric_definitions.get(f'{column}_{aggregation}', {})},
                          ensure_ascii=False, default=str)

    @workspace_tool()
    def search_memory(role: str, query: str) -> str:
        """Hybrid (vector + keyword) retrieval over agent memory. role: analyst or report_designer."""
        from src.memory import MemoryService
        items = MemoryService(store).search(role, query)
        return json.dumps([{'memory_id': x['memory_id'], 'kind': x['kind'],
                            'content': x['content']} for x in items], ensure_ascii=False, indent=1)

    @workspace_tool()
    def run_analysis(session_id: str, question: str, file_ids: list[str] | None = None,
                     expected_outputs: list[str] | None = None, idempotency_key: str | None = None) -> str:
        """Enqueue analysis and return task_id immediately. Poll get_analysis_task;
        the application Worker executes the pipeline using the configured model service."""
        from src.services import Services
        from src.schemas import MessageRequest
        task = Services(store).submit(session_id, MessageRequest(content=question,
            file_ids=list(file_ids or []), expected_outputs=list(expected_outputs or []),
            idempotency_key=idempotency_key))
        return json.dumps({'task_id': task['task_id'], 'status': task['status'],
                           'poll_tool': 'get_analysis_task'}, ensure_ascii=False)

    @workspace_tool()
    def get_analysis_task(task_id: str) -> str:
        """Read a queued analysis task; only the application Worker executes it."""
        task = store.get_task(task_id)
        from src.platform_api import task_sources_visible
        if not task_sources_visible(task):
            raise StoreError('数据来源授权已撤销。', 403, 'source_not_granted')
        return json.dumps({'task_id': task_id, 'status': task['status'],
                           'result': task.get('result'), 'error': task.get('error')},
                          ensure_ascii=False, default=str)

    @workspace_tool(structured_output=True)
    def get_workflow(task_id: str) -> WorkflowToolResponse:
        """Read the authorized task DAG, node attempts and shared budget. Never starts execution."""
        from src.workflows.inspection import task_workflow
        return WorkflowToolResponse(workflow=task_workflow(store, task_id))

    @workspace_tool(structured_output=True)
    def get_evidence(task_id: str) -> EvidenceToolResponse:
        """Read current authorized metric definitions, source versions and artifact hashes for a workflow."""
        from src.workflows.inspection import task_evidence
        return EvidenceToolResponse(**task_evidence(store, task_id))

    return mcp


mcp = create_mcp_server(get_settings())


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--transport', choices=['stdio', 'streamable-http'], default='stdio')
    args = parser.parse_args()
    server = create_mcp_server(get_settings(), remote=True) if args.transport == 'streamable-http' else mcp
    server.run(transport=args.transport)
