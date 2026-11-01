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
from typing import Any

from mcp.server.fastmcp import FastMCP

from src.config import Settings, get_settings
from src.schemas import utcnow
from src.storage import Store


def create_mcp_server(settings: Settings | None = None) -> FastMCP:
    settings = settings or get_settings()
    store = Store(settings)
    mcp = FastMCP('ds-studio', instructions=(
        'DS Studio: local multi-agent data analysis workbench. Use query_metric '
        'for single scalar aggregations (deterministic, no model), run_analysis '
        'for multi-step analysis or reports (spawns the agent pipeline), and '
        'search_memory to recall verified task experience.'))

    def _brief(session: dict) -> dict:
        return {'session_id': session['session_id'], 'title': session.get('title', ''),
                'created_at': session.get('created_at'), 'message_count': len(session.get('messages', [])),
                'task_count': len(session.get('tasks', []))}

    @mcp.tool()
    def list_sessions() -> str:
        """List recent conversations in the local workspace."""
        return json.dumps([_brief(s) for s in store.list_sessions()], ensure_ascii=False, indent=1)

    @mcp.tool()
    def list_files(session_id: str) -> str:
        """List files available to a conversation (uploads + knowledge base)."""
        items = store.list_files(session_id)
        return json.dumps([{'file_id': i['file_id'], 'name': i['name'], 'source': i['source'],
                            'profile_status': i.get('profile_status')} for i in items],
                          ensure_ascii=False, indent=1)

    @mcp.tool()
    def dataset_profile(session_id: str, file_id: str) -> str:
        """Column names, dtypes, row count and quality warnings for one file."""
        item = store.get_file(file_id, session_id)
        profiles = item.get('profiles') or ([item['profile']] if item.get('profile') else [])
        return json.dumps({'name': item['name'], 'tables': [
            {'table': p.get('sheet_or_table'), 'columns': p.get('columns')[:60],
             'dtypes': p.get('dtypes'), 'row_count': p.get('row_count'),
             'quality_warnings': p.get('quality_warnings', [])[:8]} for p in profiles]},
            ensure_ascii=False, indent=1)

    @mcp.tool()
    def query_metric(session_id: str, file_id: str, column: str, aggregation: str) -> str:
        """Deterministic scalar aggregation over one column (mean/median/sum/
        count/std/min/max/nunique). Runs without any model involvement."""
        from src.data import DataService
        from src.schemas import TaskSpec
        task = TaskSpec(session_id=session_id, request=f'{aggregation} {column}', file_ids=[file_id])
        with store.lock:
            store.create_task(task)
        analysis = DataService(store).analyze(task, file_id, 'aggregate', aggregations={column: [aggregation]})
        store.update_task(task.task_id, status='succeeded', stage='completed', finished_at=utcnow(),
                          result={'analysis_ids': [analysis.analysis_id],
                                  'final_response': f'{column} {aggregation} 完成。'})
        value = analysis.metrics.get(f'{column}_{aggregation}')
        return json.dumps({'metric_key': f'{column}_{aggregation}', 'value': value,
                           'definitions': analysis.metric_definitions.get(f'{column}_{aggregation}', {})},
                          ensure_ascii=False, default=str)

    @mcp.tool()
    def search_memory(role: str, query: str) -> str:
        """Hybrid (vector + keyword) retrieval over agent memory. role: analyst or report_designer."""
        from src.memory import MemoryService
        items = MemoryService(store).search(role, query)
        return json.dumps([{'memory_id': x['memory_id'], 'kind': x['kind'],
                            'content': x['content']} for x in items], ensure_ascii=False, indent=1)

    @mcp.tool()
    def run_analysis(session_id: str, question: str, file_ids: list[str] | None = None,
                     expected_outputs: list[str] | None = None) -> str:
        """Run the full multi-agent pipeline for one question (may take minutes;
        uses the configured model service). Returns the verified final answer."""
        from src.jobs import dispatch_task
        from src.schemas import TaskSpec, new_id, utcnow

        spec = TaskSpec(session_id=session_id, request=question, file_ids=list(file_ids or []),
                        expected_outputs=list(expected_outputs or []))
        with store.lock:
            task = store.create_task(spec, kind='message', idempotency_key=new_id(),
                                     request_digest=new_id())
            store.append_message(session_id, 'user', question, task_id=task['task_id'], file_ids=list(file_ids or []))

        def cancelled():
            return store.get_task(task['task_id'])['cancel_requested']

        def event(event_type: str = 'progress', message: str = '', **details):
            store.add_event(task['task_id'], event_type, message, **details)

        dispatch_task(task, store, event, cancelled)
        final = store.get_task(task['task_id'])
        return json.dumps({'status': final['status'], 'final_response': final.get('final_response'),
                           'analysis_ids': (final.get('result') or {}).get('analysis_ids', []),
                           'report_ids': (final.get('result') or {}).get('report_ids', [])},
                          ensure_ascii=False, indent=1)

    return mcp


mcp = create_mcp_server(get_settings())


if __name__ == '__main__':
    mcp.run(transport='stdio')
