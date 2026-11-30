"""Local HTTP boundary. No agent loops or analysis run inside request handlers."""
from contextlib import asynccontextmanager
import asyncio
import importlib
import json
import time
from uuid import uuid4
from pathlib import Path

from fastapi import FastAPI, Header, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from src.config import Settings
from src.schemas import MessageRequest, TaskSpec, utcnow
from src.services import Services
from src.storage import Store, StoreError, identifier
from src.telemetry import summarize_task
from src.report_catalog import list_report_versions
from src.api_contracts import (SessionResponse, SessionListResponse, TaskResponse,
    AcceptedTaskResponse, ArtifactListResponse, FileListResponse, EventPageResponse, DatabasePreviewResponse)


class SessionRequest(BaseModel):
    title: str = Field(default='新会话', min_length=1, max_length=200)


class DatabasePreviewRequest(BaseModel):
    model_config = {'extra': 'forbid'}
    source_id: str = Field(min_length=1, max_length=80)
    table: str = Field(min_length=1, max_length=100)
    limit: int = Field(default=20, ge=1, le=50)


class BusinessMetricRequest(BaseModel):
    model_config = {'extra': 'forbid'}
    metric_id: str
    source_id: str = 'olist'
    start_date: str | None = None
    end_date: str | None = None


def create_app(settings: Settings | None = None, *, frontend_dist: Path | None = None) -> FastAPI:
    store = Store(settings)
    services = Services(store)

    @asynccontextmanager
    async def lifespan(app):
        if store.settings.worker_mode == 'leased':
            from src.leases import LeaseQueue
            LeaseQueue(store).verify_storage()
        store.refresh_kb()
        yield
        from src import tracing
        tracing.shutdown()

    application = FastAPI(title='DS Project API', version='1.0.0', lifespan=lifespan)
    application.state.store = store

    # CORS 配置
    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            'http://localhost:5173',
            'http://127.0.0.1:5173',
            'http://localhost:8000',
            'http://127.0.0.1:8000',
        ],
        allow_credentials=True,
        allow_methods=['*'],
        allow_headers=['*'],
    )

    @application.middleware('http')
    async def request_id(request, call_next):
        request.state.request_id = uuid4().hex
        from src.tracing import request_context
        carrier = {'request_id': request.state.request_id}
        parent = request.headers.get('traceparent', '')
        if __import__('re').fullmatch(r'[0-9a-f]{2}-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}', parent):
            carrier['traceparent'] = parent
        token = request_context.set(carrier)
        try:
            response = await call_next(request)
        finally:
            request_context.reset(token)
        response.headers['X-Request-ID'] = request.state.request_id
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    def error(request, status, code, message, details=None):
        return JSONResponse(status_code=status, content=dict(code=code, message=message,
                            request_id=getattr(request.state, 'request_id', ''), details=details))

    @application.exception_handler(StoreError)
    async def store_error(request, exc):
        return error(request, exc.status, exc.code, str(exc))

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        # Non-StoreError failures still answer in the standard envelope so the
        # frontend can surface them consistently.
        return JSONResponse(status_code=500, content=dict(
            code='internal_error', message='服务内部错误，请稍后重试；已保存的数据不受影响。',
            request_id=str(uuid4()), details=None))

    @application.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        details = [{'loc': list(e['loc']), 'message': e['msg'], 'type': e['type']} for e in exc.errors()]
        return error(request, 422, 'validation_error', 'Invalid request parameters', details)

    prefix = '/api/v1'
    from src.platform_api import register_platform, task_sources_visible
    register_platform(application, store)
    from src.channels.feishu.api import register as register_feishu
    register_feishu(application, store)
    from src.task_reviews import register_reviews
    register_reviews(application, store, prefix)
    from src.semantic_api import register_semantics
    register_semantics(application, store, services, prefix)
    from src.memory_api import register_memory
    register_memory(application, store, prefix)

    @application.get(prefix + '/engineering/capabilities')
    def capabilities():
        from src.engineering import capability_status
        return capability_status(store)

    @application.get(prefix + '/engineering/metrics')
    def business_metrics(query: str = ''):
        from src.semantic_api import visible_metrics
        return {'items': visible_metrics(store, query)}

    @application.post(prefix + '/sessions/{session_id}/metrics/query', status_code=202)
    def query_business_metric(session_id: str, request: BusinessMetricRequest):
        from src.semantic import compile_metric
        from src.semantic_catalog import require_source
        require_source(request.source_id)
        compiled = compile_metric(request.metric_id, request.start_date, request.end_date)
        sources, tables, _ = services.database_selection([request.source_id],
            {request.source_id: compiled['metric']['tables']})
        with store.lock:
            store.get_session(session_id)
            spec = TaskSpec(session_id=session_id, request='按标准口径查询：' + compiled['metric']['name'],
                intent='business_metric', database_source_ids=sources, database_tables=tables,
                constraints={'business_metric': request.model_dump(), 'database_sources_explicit': True,
                             'database_tables_explicit': True})
            task = store.create_task(spec, kind='business_metric')
            return dict(task_id=task['task_id'], status=task['status'])

    @application.get(prefix + '/engineering/observations')
    def observations():
        from src.engineering import task_observations
        return task_observations(store)

    @application.get(prefix + '/ready')
    def ready():
        from src.engineering import readiness
        result = readiness(store)
        return JSONResponse(status_code=200 if result['status'] == 'ready' else 503, content=result)

    @application.get(prefix + '/engineering/deployment')
    def deployment():
        from src.engineering import deployment_status
        return deployment_status(store)

    @application.get(prefix + '/engineering/evaluations')
    def evaluations():
        tasks = [t for t in store.list_tasks() if t.get('kind') == 'benchmark'][-30:]
        return {'items': [dict(task_id=t['task_id'], status=t['status'],
            report=store.read_json(f'state/evaluations/{t["task_id"]}.json')) for t in reversed(tasks)]}

    @application.get(prefix + '/engineering/business-evaluations')
    def business_evaluations():
        from src.business_evals import business_runs
        return {'items': business_runs(store)}

    @application.get(prefix + '/engineering/workflow-evaluations')
    def workflow_evaluations():
        # Only explicitly exported aggregate synthetic reports are public here.
        # Private scratch Stores, prompts, credentials and task files stay out.
        directory=Path(__file__).resolve().parents[1]/'config/benchmarks/results'
        items=[]
        for path in sorted(directory.glob('*.json'),reverse=True)[:30]:
            if path.stat().st_size>100000: continue
            value=json.loads(path.read_text(encoding='utf-8'))
            if value.get('scope')=='synthetic_cases_only': items.append(value)
        return {'items':sorted(items,key=lambda x:x['started_at'],reverse=True)}

    @application.post(prefix + '/sessions/{session_id}/evaluations', status_code=202)
    def evaluate(session_id: str, split: str = 'all'):
        if split not in {'all', 'development', 'heldout'}:
            raise StoreError('Unknown benchmark split', 422)
        with store.lock:
            store.get_session(session_id)
            pending = next((t for t in store.list_tasks() if t.get('kind') == 'benchmark'
                and t['session_id'] == session_id and t['status'] not in {'succeeded', 'failed', 'cancelled', 'interrupted'}), None)
            if pending:
                return dict(task_id=pending['task_id'], status=pending['status'])
            spec = TaskSpec(session_id=session_id, request='运行离线组件回归基准', intent='benchmark',
                constraints={'benchmark_split': split})
            task = store.create_task(spec, kind='benchmark')
            return dict(task_id=task['task_id'], status=task['status'])

    @application.get(prefix + '/health')
    def health():
        from src.leases import worker_status
        worker = worker_status(store)
        return dict(status='ok', worker=worker, models_configured=bool(store.settings.api_key.get_secret_value()),
                    streaming=dict(enabled=getattr(store.settings, 'sse_stream_enabled', False), protocol='sse-v1'),
                    sandbox_image=store.settings.docker_image,
                    database=dict(configured=bool(store.settings.db_enabled and store.settings.db_user and store.settings.db_password.get_secret_value())),
                    limits=dict(max_tool_calls=store.settings.max_tool_calls,
                                max_agent_steps=store.settings.max_agent_steps,
                                task_timeout_seconds=store.settings.task_timeout_seconds,
                                max_upload_bytes=store.settings.max_upload_bytes,
                                max_task_input_bytes=store.settings.max_task_input_bytes,
                                max_files_per_task=store.settings.max_files_per_task))

    @application.post(prefix + '/sessions', status_code=201, response_model=SessionResponse)
    def new_session(request: SessionRequest = SessionRequest()):
        return store.new_session(request.title)

    @application.get(prefix + '/sessions', response_model=SessionListResponse)
    def sessions(summary: bool = False):
        store.backfill_session_titles()
        items = store.list_sessions()
        if summary:
            items = [{k:v for k,v in item.items() if k not in {'messages','tasks'}} for item in items]
        elif store.platform:
            items = [session_payload(item['session_id']) for item in items]
        return {'items': items}

    def session_payload(session_id: str) -> dict:
        with store.lock:
            record = store.get_session(session_id)
            logs = []
            tasks = []
            hidden = set()
            for tid in record.get('tasks', []):
                item = store.get_task(tid)
                if not task_sources_visible(item):
                    hidden.add(tid)
                    continue
                tasks.append(item)
                if item.get('kind', 'message') in {'message', 'semantic_query'}:
                    logs.append(dict(task_id=tid, question=item['spec']['request'],
                                     status=item['status'], created_at=item['created_at'],
                                     source_resolution=item.get('source_resolution'),
                                     telemetry=summarize_task(item, store.list_events(tid), settings=store.settings)))
            visible_tasks = [item['task_id'] for item in tasks if item.get('kind') != 'database_preview']
            messages = [
                dict(message, content='此任务使用的数据来源已不在当前授权范围内。', task_id=None)
                if message.get('task_id') in hidden and message['role'] == 'assistant'
                else dict(message, task_id=None) if message.get('task_id') in hidden else message
                for message in record.get('messages', [])
            ]
            return dict(record, messages=messages, tasks=visible_tasks, question_logs=logs,
                        report_versions=list_report_versions(store, session_id, tasks))

    @application.get(prefix + '/sessions/{session_id}', response_model=SessionResponse)
    def session(session_id: str):
        return session_payload(session_id)

    @application.patch(prefix + '/sessions/{session_id}', response_model=SessionResponse)
    def rename_session(session_id: str, request: SessionRequest):
        store.rename_session(session_id, request.title)
        return session_payload(session_id)

    @application.delete(prefix + '/sessions/{session_id}/messages', status_code=204)
    def clear_session(session_id: str):
        store.clear_session(session_id)
        return Response(status_code=204)

    @application.get(prefix + '/database/sources')
    def database_sources():
        from src.database import DatabaseService
        return {'items': DatabaseService(store).list_sources()}

    @application.get(prefix + '/database/sources/{source_id}/catalog')
    def database_catalog(source_id: str):
        from src.database import DatabaseService
        return DatabaseService(store).catalog(source_id)

    @application.post(prefix + '/sessions/{session_id}/database/preview', response_model=DatabasePreviewResponse)
    def database_preview(session_id: str, request: DatabasePreviewRequest):
        # This endpoint accepts only a configured relation, never arbitrary SQL.
        # Preview is bounded and uses the exact policy/snapshot path of analysis.
        from src.database import DatabaseService
        store.get_session(session_id)
        sources, tables, _ = services.database_selection([request.source_id], {request.source_id: [request.table]})
        spec = TaskSpec(session_id=session_id, request=f'预览数据库表 {request.table}', intent='database_preview',
                        database_source_ids=sources, database_tables=tables,
                        constraints={'database_sources_explicit': True, 'database_tables_explicit': True})
        with store.lock:
            store.create_task(spec, kind='database_preview')
            store.update_task(spec.task_id, status='running', stage='database_preview', started_at=utcnow())
        try:
            result = DatabaseService(store).preview(spec, request.source_id, request.table, request.limit)
            store.add_event(spec.task_id, 'sql_completed', '数据库表预览完成', source_id=request.source_id,
                            row_count=result['row_count'], duration_seconds=result['duration_seconds'], query_id=result['query_id'])
            store.update_task(spec.task_id, status='succeeded', stage='completed', finished_at=utcnow(),
                              result={'query_id': result['query_id']})
            return {**result, 'task_id': spec.task_id}
        except BaseException as exc:
            reason = str(exc) if isinstance(exc, StoreError) else '数据库预览未完成。'
            store.update_task(spec.task_id, status='failed', stage='failed', finished_at=utcnow(),
                              error=reason)
            raise

    @application.delete(prefix + '/sessions/{session_id}', status_code=204)
    def delete_session(session_id: str):
        store.delete_session(session_id)
        return Response(status_code=204)

    @application.post(prefix + '/sessions/{session_id}/files', status_code=201, response_model=FileListResponse)
    async def upload(session_id: str, files: list[UploadFile]):
        return {'items': await services.upload(session_id, files)}

    @application.get(prefix + '/sessions/{session_id}/files', response_model=FileListResponse)
    def files(session_id: str):
        return {'items': store.list_files(session_id)}

    @application.post(prefix + '/sessions/{session_id}/messages', status_code=202, response_model=AcceptedTaskResponse)
    def message(session_id: str, request: MessageRequest, idempotency_key: str | None = Header(default=None)):
        task = services.submit(session_id, request, idempotency_key)
        return {k: task.get(k) for k in ('session_id', 'message_id', 'task_id', 'status')}

    @application.get(prefix + '/tasks/{task_id}', response_model=TaskResponse)
    def task(task_id: str):
        with store.lock:
            record = store.get_task(task_id)
            if record['spec'].get('constraints', {}).get('source_mode'):
                private = {'source_actor_id', 'source_options', 'source_retry_selection', 'bound_sources'}
                spec = {**record['spec'], 'constraints': {key: value for key, value in
                        record['spec']['constraints'].items() if key not in private}}
                record = {**record, 'spec': spec}
            from src.task_stream import stream_times
            return dict(record, telemetry=summarize_task(record, store.list_events(task_id), settings=store.settings,
                                                        stream_times=stream_times(store,record)))

    from src.api_contracts import WorkflowResponse

    @application.post(prefix+'/sessions/{session_id}/after-sales-example')
    def after_sales_example(session_id: str):
        from src.file_domains import load_trial_files
        return load_trial_files(store,session_id)

    @application.get(prefix+'/tasks/{task_id}/policy-clause')
    def policy_clause(task_id: str):
        from fastapi.responses import PlainTextResponse
        from src.file_domains import clause_for_task
        record=store.get_task(task_id)
        task=TaskSpec.model_validate(record['spec'])
        binding=task.constraints.get('file_domain')
        if not binding or record['status']!='succeeded':
            raise StoreError('没有已交付的制度引用。',404,'policy_not_found')
        _,policy=clause_for_task(store,task,binding)
        return PlainTextResponse(policy['filename']+'\n'+policy['clause'],headers={'Cache-Control':'no-store'})

    @application.get(prefix + '/tasks/{task_id}/workflow', response_model=WorkflowResponse | None)
    def task_workflow(task_id: str):
        from src.workflows.inspection import task_workflow as inspect_workflow
        return inspect_workflow(store, task_id)

    @application.get(prefix + '/tasks/{task_id}/nodes/{node_id}')
    def workflow_node(task_id: str, node_id: str):
        from src.storage import identifier
        ledger = task_workflow(task_id)
        node = (ledger or {}).get('nodes', {}).get(identifier(node_id))
        if node is None:
            raise StoreError('工作流节点不存在。', 404, 'not_found')
        return node

    @application.get(prefix + '/tasks/{task_id}/evidence')
    def workflow_evidence(task_id: str):
        from src.workflows.inspection import task_evidence
        return task_evidence(store, task_id)

    @application.get(prefix + '/tasks/{task_id}/events', response_model=EventPageResponse)
    def events(task_id: str, after: int = Query(default=0, ge=0)):
        store.get_task(task_id)
        items = store.list_events(task_id, after)
        return {'items': items, 'cursor': items[-1]['seq'] if items else after}

    @application.get(prefix + '/tasks/{task_id}/stream')
    async def task_stream(task_id: str, request: Request, after: int = Query(default=0, ge=0, le=2**63 - 1),
                          last_event_id: str | None = Header(default=None)):
        """Subscribe to an existing task; this endpoint never invokes an Agent.

        FastAPI's documented StreamingResponse accepts this async iterator:
        https://fastapi.tiangolo.com/advanced/custom-response/#streamingresponse
        Disk reads run outside the ASGI event loop; a disconnect only unsubscribes.
        """
        if not getattr(store.settings, 'sse_stream_enabled', False):
            raise StoreError('当前服务使用状态轮询。', 404, 'stream_disabled')
        store.get_task(task_id)
        if last_event_id is not None:
            if not last_event_id.isascii() or not last_event_id.isdigit() or len(last_event_id) > 19:
                raise StoreError('无效的任务流游标。', 422, 'invalid_stream_cursor')
            after = max(after, int(last_event_id))
            if after > 2**63 - 1:
                raise StoreError('无效的任务流游标。', 422, 'invalid_stream_cursor')
        from src.task_stream import StreamJournal, final_payload
        from src.storage import TERMINAL
        journal = StreamJournal(store, task_id)

        def frame(event):
            ident = f'id: {event["seq"]}\n' if event.get('seq') is not None else ''
            return ident + 'event: ' + event['kind'] + '\ndata: ' + json.dumps(event, ensure_ascii=False, separators=(',', ':')) + '\n\n'

        async def events():
            cursor = after
            last_ping = time.monotonic()
            try:
                initial = await asyncio.to_thread(store.get_task, task_id)
            except (OSError, ValueError, StoreError):
                yield frame(dict(kind='stream_unavailable', seq=None, task_id=task_id,
                                 data={'message': '实时订阅暂不可用，继续使用任务状态。'}))
                return
            if initial['status'] not in TERMINAL:
                yield frame(dict(kind='status', seq=None, task_id=task_id,
                    data={'status': initial['status'], 'text': '已受理，正在等待执行。' if initial['status'] == 'queued' else '任务正在处理。'}))
            while not await request.is_disconnected():
                try:
                    page = await asyncio.to_thread(journal.read, cursor)
                    if page['gap']:
                        current = await asyncio.to_thread(store.get_task, task_id)
                        checkpoint = await asyncio.to_thread(journal.checkpoint)
                        if current['status'] in TERMINAL:
                            data = await asyncio.to_thread(final_payload, store, current)
                            yield frame(dict(kind='final', seq=page['last_seq'] + (page['last_kind'] != 'final'),
                                             task_id=task_id, data=data))
                            return
                        cursor = max(0, page['first_seq'] - 1, checkpoint['seq'])
                        yield frame(dict(kind='snapshot', seq=cursor, task_id=task_id,
                                         data={'status': current['status'], 'answer': checkpoint['answer'],
                                               'verified': bool(checkpoint['answer'])}))
                    for item in page['items']:
                        if item['seq'] <= cursor:
                            continue
                        cursor = item['seq']
                        yield frame(item)
                        if item['kind'] == 'final':
                            return
                    current = await asyncio.to_thread(store.get_task, task_id)
                    if current['status'] in TERMINAL:
                        # Old jobs and a stream-disk failure still have a stable
                        # terminal snapshot. Canonical task state is authoritative.
                        if cursor < page['last_seq']:
                            continue
                        if page['last_kind'] == 'final':
                            return
                        terminal_seq = max(page['last_seq'] + 1, 1)
                        if after < terminal_seq:
                            data = await asyncio.to_thread(final_payload, store, current)
                            yield frame(dict(kind='final', seq=terminal_seq, task_id=task_id, data=data))
                        return
                    if time.monotonic() - last_ping >= 2:
                        yield ': heartbeat\n\n'
                        last_ping = time.monotonic()
                    await asyncio.sleep(.15)
                except (OSError, ValueError, StoreError):
                    yield frame(dict(kind='stream_unavailable', seq=None, task_id=task_id,
                                     data={'message': '实时订阅暂不可用，继续使用任务状态。'}))
                    return
        return StreamingResponse(events(), media_type='text/event-stream',
                                 headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})

    @application.post(prefix + '/tasks/{task_id}/cancel', status_code=202)
    def cancel(task_id: str):
        return services.cancel(task_id)

    @application.post(prefix + '/tasks/{task_id}/retry', status_code=202)
    def retry(task_id: str, idempotency_key: str | None = Header(default=None)):
        return services.retry(task_id, idempotency_key)

    @application.get(prefix + '/tasks/{task_id}/artifacts', response_model=ArtifactListResponse)
    def artifacts(task_id: str):
        task = store.get_task(task_id)
        deliverable = task['status'] in {'succeeded', 'waiting_user'}
        return {'items': [dict(**a.model_dump(), downloadable=deliverable) for a in store.list_artifacts(task_id)]}

    @application.get(prefix + '/artifacts/{artifact_id}/download')
    def download(artifact_id: str):
        artifact = store.get_artifact(artifact_id)
        task = store.get_task(artifact.task_id)
        if task['status'] not in {'succeeded', 'waiting_user'}:
            raise StoreError('Artifacts from unfinished or unsuccessful tasks are not available for download', 409, 'incomplete_artifact')
        if artifact.kind == 'report':
            from src.reporting import ReportService
            ReportService(store).read_report(TaskSpec.model_validate(task['spec']), artifact_id)
        elif task['spec'].get('database_source_ids'):
            from src.semantic_graph import authorize_derived_artifact
            authorize_derived_artifact(store, task, artifact)
        from src.chart_svg import chart_csp
        csp = ('sandbox allow-scripts; ' + chart_csp() if artifact.kind == 'report' and artifact.mime_type == 'text/html'
               else "sandbox; default-src 'none'")
        return FileResponse(store.resolve_artifact(artifact_id), filename=artifact.name,
                            media_type=artifact.mime_type, content_disposition_type='attachment',
                            headers={'Content-Security-Policy': csp})

    @application.get(prefix + '/artifacts/{artifact_id}/preview')
    def preview(artifact_id: str):
        from src.reporting import ReportService
        from src.chart_svg import chart_csp
        artifact = store.get_artifact(artifact_id)
        if artifact.kind != 'report' or artifact.mime_type != 'text/html':
            raise StoreError('仅支持已交付 HTML 报告的安全预览。', 422, 'invalid_preview')
        task = store.get_task(artifact.task_id)
        ReportService(store).read_report(TaskSpec.model_validate(task['spec']), artifact_id)
        return FileResponse(store.resolve_artifact(artifact_id), media_type='text/html',
            filename=artifact.name, content_disposition_type='inline', headers={
                'Content-Security-Policy':'sandbox allow-scripts allow-downloads; '+chart_csp(),
                'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

    @application.get(prefix + '/kb/files', response_model=FileListResponse)
    def kb_files():
        return {'items': [f for f in store._index('files').values() if f['source'] == 'kb' and f.get('active', True)]}

    @application.post(prefix + '/kb/refresh', status_code=202)
    def kb_refresh():
        with store.lock:
            session_id = store.read_json('state/kb_session.json')
            if session_id:
                try:
                    store.get_session(session_id)
                except StoreError as exc:
                    if exc.status != 404:
                        raise
                    session_id = None
            if not session_id:
                session_id = store.new_session('KB 索引维护')['session_id']
                store.write_json('state/kb_session.json', session_id)
            task = store.create_task(TaskSpec(session_id=session_id, request='Refresh KB index', intent='kb_refresh'), kind='kb_refresh')
            return {'task_id': task['task_id'], 'status': task['status']}

    def memory_service(owner):
        if owner not in {'analyst', 'report_designer'}:
            raise StoreError('Unknown memory owner', 422, 'invalid_owner')
        try:
            return importlib.import_module('src.memory').MemoryService(store)
        except ModuleNotFoundError:
            return None

    @application.get(prefix + '/memories/{agent}')
    def memories(agent: str):
        service = memory_service(agent)
        return {'items': [x.model_dump() if hasattr(x, 'model_dump') else x for x in service.list(agent)] if service else [],
                'ready': service is not None}

    class MemoryInvalidation(BaseModel):
        reason: str = Field(min_length=1, max_length=1000)

    @application.post(prefix + '/memories/{agent}/{memory_id}/invalidate')
    def invalidate_memory(agent: str, memory_id: str, body: MemoryInvalidation):
        service = memory_service(agent)
        service.invalidate(agent, memory_id, body.reason)
        return {'status': 'invalidated'}

    @application.get(prefix + '/sessions/{session_id}/knowledge-index')
    def knowledge_index_status(session_id: str):
        from src.knowledge_index import KnowledgeIndex
        return KnowledgeIndex(store).status(session_id)

    @application.post(prefix + '/sessions/{session_id}/knowledge-index', status_code=202)
    def queue_knowledge_index(session_id: str):
        from src.knowledge_index import KnowledgeIndex
        task = KnowledgeIndex(store).enqueue(session_id, force=True)
        return {'task_id': task['task_id'], 'status': task['status']}

    @application.delete(prefix + '/memories/{agent}/{memory_id}', status_code=204)
    def delete_memory(agent: str, memory_id: str):
        identifier(memory_id)
        service = memory_service(agent)
        if service is None:
            raise StoreError('Memory service is not ready', 503, 'not_ready')
        service.delete(agent, memory_id)
        return Response(status_code=204)

    from src.web import register_web
    register_web(application, frontend_dist)
    return application


app = create_app()
