"""Business-node checkpoints stored in the existing transactional task ledger.

No pickled model state is accepted. This is node-boundary recovery, not a
claim of resuming an interrupted tool or external request exactly once.
"""
import hashlib
import json
from src.schemas import utcnow
from src.storage import StoreError

GRAPH_VERSION = 'dag-v1'


def fingerprint(runtime):
    task = runtime.task
    from src.build_info import source_fingerprint
    session = runtime.store.get_session(task.session_id)
    data = dict(request=task.request, files={fid: runtime.store.get_file(fid, task.session_id)['hash']
                    for fid in task.file_ids}, sources=task.database_source_ids,
                knowledge_versions={f['file_id']:f['hash'] for f in runtime.store.list_files(task.session_id)
                                    if f['source']=='kb'},
                tables=task.database_tables, outputs=task.expected_outputs,
                semantic_release=task.constraints.get('semantic_release'),
                workspace=session.get('workspace_id', 'default'), graph=GRAPH_VERSION,
                implementation=source_fingerprint(),
                provider=runtime.store.settings.base_url,
                role_profile=getattr(runtime.store.settings, 'workflow_role_profile', 'seven'),
                specialist_output_caps={role:getattr(runtime.store.settings,role+'_max_output_tokens',None)
                    for role in ('planner','retriever','sql_analyst','verifier')},
                model_options={p: [getattr(runtime.store.settings, p + '_' + key, None)
                    for key in ('temperature', 'enable_thinking', 'max_output_tokens')]
                    for p in ('main', 'analyst', 'report')},
                models=[getattr(runtime.store.settings, p + '_model', '')
                        for p in ('main', 'analyst', 'report', 'planner', 'retriever', 'sql_analyst', 'verifier')])
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def save(runtime, ledger):
    ledger['updated_at'] = utcnow()
    budget = getattr(runtime, 'workflow_budget', None)
    if budget:
        ledger['budget'] = budget.snapshot()
    # Store serializes under a file lock or a PostgreSQL transaction lock.
    runtime.store.update_task(runtime.task.task_id, workflow=json.loads(json.dumps(ledger)))


def verify_analysis(runtime, aid):
    analysis = runtime.authorize_analysis(aid)
    for fid, digest in analysis.input_versions.items():
        if fid not in runtime.task.file_ids:
            raise StoreError('分析引用了本任务未选择的文件。', 403, 'file_not_selected')
        record = runtime.store.get_file(fid, runtime.task.session_id)
        # authorize_analysis -> Store.get_analysis has already resolved and
        # hashed every input. Do not hash large files two additional times.
        if record['hash'] != digest:
            raise StoreError('分析输入已发生变化。', 409, 'stale_source')
    return analysis


def evidence(runtime, ids):
    result = []
    for aid in dict.fromkeys(ids):
        analysis = verify_analysis(runtime, aid)
        result.append(dict(analysis_id=aid, metrics=analysis.metrics,
                           metric_definitions=analysis.metric_definitions,
                           input_versions=analysis.input_versions, db_refs=analysis.db_refs,
                           artifacts=[dict(artifact_id=ref, hash=runtime.store.get_artifact(ref).hash)
                                      for ref in analysis.table_ids + analysis.chart_ids + analysis.script_ids],
                           queries=[dict(artifact_id=ref['sql_artifact_id'],
                               sql=runtime.store.resolve_artifact(ref['sql_artifact_id']).read_text(encoding='utf-8')[:10000])
                               for ref in analysis.db_refs if ref.get('sql_artifact_id')],
                           limitations=analysis.limitations))
    return result


def load_parent(runtime, current_fingerprint):
    record = runtime.store.get_task(runtime.task.task_id)
    lease = getattr(runtime.store, 'lease', None)
    if lease and lease.token > 1:
        ledger = record.get('workflow')
        if ledger and ledger.get('fingerprint') == current_fingerprint and ledger.get('graph_version') == GRAPH_VERSION:
            return json.loads(json.dumps(ledger))
    parent_id = record.get('retry_of') or runtime.task.parent_task_id
    if not parent_id:
        return None
    parent = runtime.store.get_task(parent_id)
    if parent['session_id'] != runtime.task.session_id:
        return None
    ledger = parent.get('workflow')
    if not ledger or ledger.get('fingerprint') != current_fingerprint or ledger.get('graph_version') != GRAPH_VERSION:
        return None
    return json.loads(json.dumps(ledger))
