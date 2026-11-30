"""Real SDK client + stdio server + Worker, using scripted LLMs and synthetic data."""
import asyncio
import argparse
import json
import os
from pathlib import Path
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from src.agents import run_task
from src.config import Settings
from src.jobs import Worker, dispatch_task
from src.schemas import new_id
from src.storage import Store
from eval_workflows import scripted_factory


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--with-otel', action='store_true', help='Verify actual local HTTP OTLP receipt too')
    args = parser.parse_args()
    received, collector, collector_thread = [], None, None
    if args.with_otel:
        from http.server import BaseHTTPRequestHandler, HTTPServer
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(200)
                self.end_headers()
            def log_message(self, *_):
                pass
        collector = HTTPServer(('127.0.0.1', 0), Handler)
        collector_thread = threading.Thread(target=collector.serve_forever, daemon=True)
        collector_thread.start()
    workspace = ROOT / '.runtime' / 'workflow-mcp' / new_id()
    settings = Settings(workspace=workspace, _env_file=None, platform_enabled=False, db_enabled=False,
        embedding_backend='local', workflow_v2_enabled=True, model_streaming_enabled=False,
        workflow_token_budget=1000000, workflow_max_model_calls=20)
    if collector:
        settings.otel_endpoint = f'http://127.0.0.1:{collector.server_port}'
    store = Store(settings)
    sid = store.new_session('Isolated stdio client acceptance')['session_id']
    path = workspace / 'KB' / 'sample.csv'
    path.write_text('amount\n10\n20\n30\n', encoding='utf-8')
    fid = store.register_file(path, path.name, None, source='kb')['file_id']
    stop = threading.Event()
    failures = []

    def runner(task, active_store, event, cancelled):
        if active_store.get_task(task.task_id).get('kind') != 'message':
            return dispatch_task(task, active_store, event, cancelled)
        factory = scripted_factory(active_store, task, fid, 'mean', 'dag')
        return run_task(task, active_store, event, cancelled, model_factory=factory)

    def work():
        worker = Worker(Store(settings))
        try:
            while not stop.is_set():
                worker.run_once(runner=runner, subprocess_mode=False)
                stop.wait(.1)
        except BaseException as exc:
            failures.append(type(exc).__name__)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    # No database, remote embedding or live model request is permitted in this
    # probe. The server only submits; the isolated Worker uses scripted models.
    env = {**os.environ, 'DS_WORKSPACE': str(workspace), 'PLATFORM_ENABLED': 'false',
        'DB_ENABLED': 'false', 'EMBEDDING_BACKEND': 'local', 'API_KEY': 'offline-stdio-probe',
        'WORKFLOW_V2_ENABLED': 'true', 'PYTHONIOENCODING': 'utf-8'}
    params = StdioServerParameters(command=sys.executable, args=['-m', 'src.mcp_server'], env=env, cwd=str(ROOT))
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                available = {tool.name for tool in (await client.list_tools()).tools}
                assert {'run_analysis', 'get_analysis_task', 'get_workflow', 'get_evidence'} <= available
                submitted = await client.call_tool('run_analysis', dict(session_id=sid,
                    question='计算amount均值，只返回所需指标。', file_ids=[fid], idempotency_key='stdio-probe'))
                assert not submitted.isError
                task_id = json.loads(submitted.content[0].text)['task_id']
                started = time.monotonic()
                while time.monotonic() - started < 60:
                    response = await client.call_tool('get_analysis_task', {'task_id': task_id})
                    payload = json.loads(response.content[0].text)
                    if payload['status'] in {'succeeded', 'failed', 'waiting_user', 'cancelled', 'interrupted'}:
                        break
                    await asyncio.sleep(.2)
                assert payload['status'] == 'succeeded', payload['status']
                workflow = await client.call_tool('get_workflow', {'task_id': task_id})
                evidence = await client.call_tool('get_evidence', {'task_id': task_id})
                assert workflow.structuredContent['workflow']['status'] == 'succeeded'
                assert any(item['metrics'].get('amount_mean') == 20 for item in evidence.structuredContent['items'])
                repeated = await client.call_tool('run_analysis', dict(session_id=sid,
                    question='计算amount均值，只返回所需指标。', file_ids=[fid], idempotency_key='stdio-probe'))
                assert json.loads(repeated.content[0].text)['task_id'] == task_id
                result = dict(passed=True, transport='stdio', client='official_python_sdk',
                    model_mode='scripted_not_live', task_id=task_id, tool_count=len(available),
                    workflow_status='succeeded', metric_mean=20, idempotent=True,
                    structured_content=True)
                (workspace / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
                print(json.dumps(result, indent=2))
                print('Evidence directory:', workspace)
    finally:
        stop.set()
        thread.join(timeout=10)
        if collector:
            from src import tracing
            tracing.flush()
            tracing.shutdown()
            collector.shutdown()
            collector.server_close()
            collector_thread.join(timeout=2)
    assert not failures, failures
    if args.with_otel:
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
        spans = [span for raw in received
            for resource in ExportTraceServiceRequest.FromString(raw).resource_spans
            for scope in resource.scope_spans for span in scope.spans]
        nodes = [span for span in spans if span.name == 'workflow.node']
        assert len(nodes) >= 2
        assert len({span.trace_id for span in nodes}) == 1
        assert b'offline-stdio-probe' not in b''.join(received)
        assert '计算amount均值'.encode('utf-8') not in b''.join(received)
        assert b'amount\n10\n20\n30\n' not in b''.join(received)
        receipt = dict(passed=True, transport='OTLP/HTTP', node_spans=len(nodes),
                       total_spans=len(spans), same_trace=True, payloads_exported=False)
        (workspace / 'otel-receipt.json').write_text(json.dumps(receipt, indent=2), encoding='utf-8')
        print(json.dumps(receipt, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
