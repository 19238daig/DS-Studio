"""Read-only operational evidence; no model calls in HTTP handlers."""
import time
from src.telemetry import summarize_task


def capability_status(store):
    settings = store.settings
    from src.vector_index import _ollama_reachable
    configured = settings.embedding_backend
    semantic = configured != 'local' and _ollama_reachable(settings.ollama_url)
    from src.leases import worker_status
    worker = worker_status(store)
    return dict(
        retrieval=dict(backend='ollama:' + settings.ollama_embed_model if semantic else 'local-ngram',
                       semantic=semantic, incremental=True, namespace_isolation=True,
                       note='本地语义向量' if semantic else '离线哈希向量；不代表语义模型质量'),
        memory=dict(roles=['analyst', 'report_designer'], vector_sync=True),
        fallback=dict(configured=bool(settings.llm_fallbacks), partial_stream_policy='stop_without_concatenation'),
        mcp=dict(transport='stdio', remote_configured=bool(settings.mcp_issuer_url and settings.mcp_jwks_url and settings.mcp_resource_url),
                 execution='worker_queue', command='python -m src.mcp_server'),
        worker=dict(ready=worker['ready'], concurrency=worker.get('capacity', 0),
                    mode=settings.worker_mode, instances=len(worker.get('workers', []))),
        context=dict(policy=settings.context_policy, fast_paths=settings.workflow_fast_paths),
        workflow=dict(enabled=getattr(settings, 'workflow_v2_enabled', False),
                      roles=(['main','planner','analyst','verifier','report_designer'] if settings.workflow_role_profile=='five'
                        else ['main', 'planner', 'retriever', 'sql_analyst', 'analyst', 'verifier', 'report_designer']),
                      max_parallel=getattr(settings, 'workflow_max_parallel', 2),
                      recovery='official_'+settings.workflow_checkpoint_backend+'_business_node_checkpoints',
                      distributed_workers=settings.worker_mode == 'leased'),
        stages=['能力修复', '评测基准', '指标语义', '用户与空间', '部署与观测'])


def task_observations(store, tasks=None):
    from src.task_stream import stream_times
    from src.platform_api import task_sources_visible
    rows = []
    phases = {}
    for task in (store.list_tasks() if tasks is None else tasks)[-200:]:
        if not task_sources_visible(task):
            continue
        if task.get('kind', 'message') not in {'message', 'semantic_query', 'business_metric'}:
            continue
        events = store.list_events(task['task_id'])
        summary = summarize_task(task, events, settings=store.settings, stream_times=stream_times(store,task))
        task_phases = {}
        for event in events:
            if event.get('type') == 'span_completed':
                name = event.get('name', 'unknown')
                stats = phases.setdefault(name, dict(name=name, calls=0, seconds=0.0))
                stats['calls'] += 1
                stats['seconds'] += event.get('duration_seconds', 0)
                task_phases[name] = round(task_phases.get(name,0)+event.get('duration_seconds',0),3)
        spec = task.get('spec') or {}
        result = task.get('result') or {}
        category = ('报告修订' if (spec.get('constraints') or {}).get('report_revision') else
                    '生成报告' if result.get('report_ids') or set(spec.get('expected_outputs',[])) & {'html','xlsx'} else
                    '指标快查' if result.get('execution_mode') in {'catalog_metric','semantic_file','semantic_query'} else '开放分析')
        rows.append(dict(task_id=task['task_id'], status=task['status'], session_id=task.get('session_id'), category=category,
                         route=(task.get('result') or {}).get('execution_mode') or 'agent',
                         checkpoint_count=len(task.get('verified_checkpoints', {})), stage_seconds=task_phases, **summary))
    times = sorted(row['elapsed_seconds'] for row in rows if row['finished'] and row['elapsed_seconds'] is not None)
    def quantile(p):
        import math
        return times[max(0, math.ceil(len(times) * p) - 1)] if times else None
    return dict(sample_count=len(rows), completed=len(times), p50_seconds=quantile(.5),
                p95_seconds=quantile(.95), success_count=sum(x['status'] == 'succeeded' for x in rows),
                phases=[dict(p, seconds=round(p['seconds'], 3)) for p in sorted(phases.values(), key=lambda x:-x['seconds'])],
                items=rows, scope='latest_200_message_tasks')


def readiness(store):
    from src.leases import worker_status
    try:
        worker = worker_status(store)
    except Exception:
        worker = dict(ready=False)
    checks = {'worker': worker['ready'],
              'frontend': ( __import__('pathlib').Path(__file__).resolve().parents[1] / 'frontend/dist/index.html').is_file()}
    try:
        if store.platform:
            with store.platform.connection() as conn:
                checks['platform_database'] = conn.execute('SELECT max(version) FROM ds_platform.migrations').fetchone()[0] >= 1
        else:
            checks['platform_database'] = True
    except Exception:
        checks['platform_database'] = False
    return dict(status='ready' if all(checks.values()) else 'not_ready', checks=checks)


def deployment_status(store):
    import shutil
    result = readiness(store)
    result.update(metadata_backend='postgresql' if store.platform else 'json',
        implementation_fingerprint=__import__('src.build_info',fromlist=['source_fingerprint']).source_fingerprint(),
        authentication=bool(store.platform),
        worker_topology='postgres_leases_shared_filesystem' if store.settings.worker_mode == 'leased' else 'single_coordinator_local_processes',
        artifacts='shared_workspace_filesystem', queue='transactional_postgresql' if store.platform else 'file_lock_queue',
        tracing=dict(configured=bool(store.settings.otel_endpoint), protocol='OTLP/HTTP',
                     flush_at_task_end=True, prompts_exported=False),
        local_quality_gate='powershell -ExecutionPolicy Bypass -File scripts/ci.ps1',
        deployment='docker compose --env-file .env up -d --build',
        disk_free_gib=round(shutil.disk_usage(store.root).free / 1024**3, 2))
    return result
