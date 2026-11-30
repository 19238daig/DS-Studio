"""MCP server tools over an in-memory client (deterministic paths only)."""
import json

import pytest

from src.config import Settings
from src.mcp_server import create_mcp_server
from src.schemas import TaskSpec
from src.storage import Store

pytestmark = pytest.mark.anyio
anyio_backend = 'asyncio'


@pytest.fixture
def mcp_store(tmp_path):
    return Store(Settings(workspace=tmp_path, _env_file=None, api_key='sk-mcp-test'))


@pytest.fixture
async def session(mcp_store):
    from mcp.shared.memory import create_connected_server_and_client_session
    server = create_mcp_server(mcp_store.settings)
    async with create_connected_server_and_client_session(server._mcp_server) as client:
        yield client


async def test_tools_are_listed_with_descriptions(session):
    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
    assert {'list_sessions', 'list_files', 'dataset_profile', 'query_metric',
            'search_memory', 'run_analysis'} <= set(tools)
    assert 'deterministic' in tools['query_metric'].description.lower()


async def test_query_metric_tool_returns_verified_value(session, mcp_store):
    s = mcp_store.new_session()['session_id']
    path = mcp_store.root / 'KB' / 'mcp.csv'
    path.write_text('pH\n3.1\n3.3\n3.5\n', encoding='utf-8')
    fid = mcp_store.refresh_kb()[0]['file_id']
    result = await session.call_tool('query_metric', {'session_id': s, 'file_id': fid,
                                                      'column': 'pH', 'aggregation': 'mean'})
    payload = json.loads(result.content[0].text)
    assert payload['value'] == 3.3
    assert payload['metric_key'] == 'pH_mean'


async def test_search_memory_tool_returns_items(session, mcp_store):
    from src.memory import MemoryService
    sid = mcp_store.new_session()['session_id']
    task = mcp_store.create_task(TaskSpec(session_id=sid, request='x'))
    memory = MemoryService(mcp_store)
    entry = memory.propose('analyst', '经验条目：分组比较用 analyze_dataset', task['task_id'])
    mcp_store.update_task(task['task_id'], status='succeeded')
    memory.finalize(task['task_id'], success=True, verified=True)

    result = await session.call_tool('search_memory', {'role': 'analyst', 'query': '分组比较'})
    items = json.loads(result.content[0].text)
    assert any('分组比较' in item['content'] for item in items)


async def test_mcp_submission_is_idempotent_and_inspection_is_structured(session, mcp_store):
    sid = mcp_store.new_session()['session_id']
    args = {'session_id': sid, 'question': 'Compute later', 'idempotency_key': 'one-submission'}
    first = await session.call_tool('run_analysis', args)
    second = await session.call_tool('run_analysis', args)
    left, right = json.loads(first.content[0].text), json.loads(second.content[0].text)
    assert left['task_id'] == right['task_id']
    assert len(mcp_store.list_tasks()) == 1
    result = await session.call_tool('get_workflow', {'task_id': left['task_id']})
    assert result.structuredContent == {'workflow': None}
    result = await session.call_tool('get_evidence', {'task_id': left['task_id']})
    assert result.structuredContent == {'items': []}
    assert mcp_store.get_task(left['task_id'])['status'] == 'queued'
