"""Authorization-filtered ontology navigation and report lineage."""
import json

from src.database import DatabaseService
from src.schemas import TaskSpec
from src.semantic_governance import SemanticGovernance
from src.storage import StoreError


def bind_documents(store, bundle, session_id, references):
    from src.backends import KnowledgeService
    from src.semantic_catalog import digest
    if not session_id:
        raise StoreError('绑定口径依据时需要提供可访问会话。', 422, 'semantic_document_session_required')
    store.get_session(session_id)
    chunks = {(chunk['file_id'], chunk['location']): chunk for chunk in KnowledgeService(store).snippets(session_id)}
    bound = []
    for ref in references:
        key = (ref['file_id'], ref['location'])
        chunk = chunks.get(key)
        if ref['metric_id'] not in bundle['metrics'] or not chunk or not chunk['location'].startswith('paragraph '):
            raise StoreError('口径依据需引用现有指标和可见的知识库文档片段。', 422, 'semantic_document_invalid')
        store.resolve_file(ref['file_id'], session_id)
        proof = {**ref, 'name': chunk['name'], 'file_hash': chunk['hash'], 'chunk_sha256': digest(chunk['text'])}
        if proof not in bound:
            bound.append(proof)
    return bound


def document_available(store, document):
    try:
        item = store.get_file(document['file_id'])
        if item['source'] != 'kb' or item['hash'] != document['file_hash']:
            return False
        store.resolve_file(item['file_id'], None)
        return True
    except StoreError:
        return False


def definition_graph(bundle):
    ontology = bundle['ontology']
    nodes, edges = {}, []

    def node(key, name, kind, tables):
        nodes[key] = dict(id=key, name=name, kind=kind, tables=sorted(set(tables)))

    def edge(source, target, relation):
        edges.append(dict(source=source, target=target, relation=relation))

    for key, entity in ontology['entities'].items():
        node('entity:' + key, entity['name'], 'entity', [entity['table']])
    for key, relation in ontology['relationships'].items():
        edge('entity:' + relation['from'], 'entity:' + relation['to'], key)
    for key, dimension in ontology['dimensions'].items():
        column = dimension['column']
        node('dimension:' + key, dimension['name'], 'dimension', [column.rsplit('.', 1)[0]])
        node('column:' + column, column, 'column', [column.rsplit('.', 1)[0]])
        edge('dimension:' + key, 'column:' + column, 'physical_mapping')
    for mid, metric in bundle['metrics'].items():
        key = 'metric:' + mid
        node(key, metric['name'], 'metric', metric['tables'])
        for column in ontology['measures'][mid]['columns']:
            node('column:' + column, column, 'column', [column.rsplit('.', 1)[0]])
            edge(key, 'column:' + column, 'calculation_input')
        for dimension in metric['dimensions']:
            edge(key, 'dimension:' + dimension, 'allowed_dimension')
        path = ontology['measures'][mid]['relationship']
        if path:
            edge(key, 'entity:' + ontology['relationships'][path]['to'], 'join_dependency')
        edge(key, 'entity:Order', 'base_grain')
    for ref in bundle.get('documents', []):
        key = 'document:' + ref['metric_id'] + ':' + ref['file_id'] + ':' + ref['location']
        metric = bundle['metrics'][ref['metric_id']]
        node(key, ref['name'] + ' · ' + ref['location'], 'document', metric['tables'])
        nodes[key]['document'] = ref
        edge('metric:' + ref['metric_id'], key, 'definition_source')
    return dict(nodes=nodes, edges=edges)


def browse_graph(store, focus=None, *, task=None, depth=1, release_id=None):
    governance = SemanticGovernance(store)
    governance.require_visible()
    state = governance.state()
    if task is not None:
        db = DatabaseService(store)
        db._selected(task, 'olist')
        bundle = governance.task_bundle(task, check_actor=True)
    else:
        db = DatabaseService(store)
        bundle = governance._release(state, release_id, for_execution=False) if release_id else governance.active()
    description = db.catalog('olist')
    visible = db._tables(task, 'olist', description) if task is not None else {
        table['qualified_name'] for table in description['tables']}
    graph = state['releases'].get(bundle['id'], {}).get('graph') or definition_graph(bundle)
    permitted = {key: value for key, value in graph['nodes'].items() if set(value['tables']) <= visible
                 and ('document' not in value or document_available(store, value['document']))}
    edges = [edge for edge in graph['edges'] if edge['source'] in permitted and edge['target'] in permitted]
    if focus and focus not in permitted:
        raise StoreError('未找到可访问的业务节点。', 404, 'semantic_node_not_found')
    if not focus:
        return dict(release_id=bundle['id'], nodes=[n for n in permitted.values() if n['kind'] == 'metric'], edges=[])
    seen = {focus}
    matches = []
    for _ in range(min(max(depth, 1), 2)):
        candidates = [e for e in edges if e not in matches and ({e['source'], e['target']} & seen)]
        matches.extend(candidates[:30-len(matches)])
        seen.update(n for e in matches for n in (e['source'], e['target']))
    return dict(release_id=bundle['id'], nodes=[permitted[n] for n in sorted(seen)], edges=matches)


def analysis_plans(analysis):
    plans = {}
    for definition in analysis.metric_definitions.values():
        plan = definition.get('semantic_plan') if isinstance(definition, dict) else None
        if plan:
            plans[plan['definition_sha256']] = plan
    return list(plans.values())


def authorize_derived_artifact(store, record, artifact):
    task = TaskSpec.model_validate(record['spec'])
    db = DatabaseService(store)
    for source in task.database_source_ids:
        # A source grant may change after the task has been delivered.
        db.catalog(source)
    if task.constraints.get('semantic_release') and artifact.kind in {'sql', 'database_query', 'report_manifest'}:
        from src.platform_db import actor_context
        if not (actor_context.get() or {}).get('platform_admin'):
            raise StoreError('原始 SQL 和运行参数需要平台审核权限。', 403, 'semantic_evidence_restricted')
    for aid in (record.get('result') or {}).get('analysis_ids', []):
        analysis = store.get_analysis(aid, task.session_id)
        for ref in analysis.db_refs:
            db.authorize_snapshot(task, ref)


def verify_reusable_plans(store, analysis):
    state = SemanticGovernance(store).state()
    for plan in analysis_plans(analysis):
        if state['releases'].get(plan['release_id'], {}).get('revoked_at'):
            raise StoreError('此证据使用了已撤回的口径，请按新口径重新计算。', 409, 'semantic_release_revoked')


def task_semantic_evidence(store, task_id):
    record = store.get_task(task_id)
    task = TaskSpec.model_validate(record['spec'])
    store.get_session(task.session_id)
    if record['status'] != 'succeeded':
        return {'items': []}
    result = record.get('result') or {}
    db = DatabaseService(store)
    governance = SemanticGovernance(store)
    state = governance.state()
    values = []
    ids = list(result.get('analysis_ids', []))
    for report_id in result.get('report_ids', []):
        report = store.get_artifact(report_id)
        if report.task_id == task_id and report.kind == 'report':
            ids.extend(report.source_ids)
    for aid in dict.fromkeys(ids):
        analysis = store.get_analysis(aid, task.session_id)
        plans = analysis_plans(analysis)
        for definition in analysis.metric_definitions.values():
            if not isinstance(definition, dict) or not definition.get('file_semantic_release'):
                continue
            fid = definition['source_file_id']
            if fid not in task.file_ids or definition['source_sha256'] != analysis.input_versions.get(fid):
                raise StoreError('文件口径证据与本轮授权来源不一致。', 409, 'semantic_evidence_changed')
            item = store.get_file(fid, task.session_id)
            values.append(dict(analysis_id=aid, release_id=definition['file_semantic_release'],
                release_sha256=definition['release_sha256'], certified=False, revoked=False,
                metrics=[{key: definition[key] for key in ('id', 'name', 'version', 'unit', 'definition')}],
                dimensions=[], columns=[definition['column']], relationships=[],
                source_file={'name': item['name'], 'sha256': item['hash']}))
        if plans:
            snapshots = [db.authorize_snapshot(task, ref) for ref in analysis.db_refs]
            for plan in plans:
                if not any(snapshot['result_hash'] == plan['result_hash'] for snapshot in snapshots):
                    raise StoreError('口径证据与查询结果不匹配。', 409, 'semantic_evidence_changed')
                release = state['releases'].get(plan['release_id'], {})
                values.append(dict(analysis_id=aid, release_id=plan['release_id'], release_sha256=plan['release_sha256'],
                    certified=plan['certified'], revoked=bool(release.get('revoked_at')),
                    metrics=[dict(id=m['id'], name=m['name'], version=m['version'], unit=m['unit'],
                                  definition=m['definition']) for m in plan['definitions']],
                    dimensions=plan['query']['dimensions'], start_date=plan['query']['start_date'],
                    end_date=plan['query']['end_date'], limit=plan['query']['limit'] if plan['limit_applied'] else None,
                    columns=plan['columns'], relationships=plan['relationships'], result_sha256=plan['result_hash'],
                    query_id=next(s['query_id'] for s in snapshots if s['result_hash'] == plan['result_hash'])))
    return {'items': values}


def report_impact(store, session_id, metric_id, release_id=None):
    store.get_session(session_id)
    graph = browse_graph(store, 'metric:' + metric_id, release_id=release_id)
    versions, edges = [], []
    tasks = [task for task in store.list_tasks() if task['session_id'] == session_id
             and task['status'] == 'succeeded' and (task.get('result') or {}).get('report_ids')]
    tasks.sort(key=lambda task: task['created_at'], reverse=True)
    scanned, projection = tasks[:50], store.read_json(lineage_path(session_id), {})
    for task in scanned:
        delivered = projection.get(task['task_id'], task['result']['report_ids'])
        try:
            evidence = task_semantic_evidence(store, task['task_id'])['items']
            releases = sorted({item['release_id'] for item in evidence
                if any(m['id'] == metric_id for m in item['metrics'])
                and (not release_id or item['release_id'] == release_id)})
            if not releases:
                continue
            for artifact_id in delivered:
                report = store.get_artifact(artifact_id)
                store.resolve_artifact(artifact_id)
                versions.append(dict(task_id=task['task_id'], artifact_id=artifact_id, release_ids=releases,
                                     name=report.name, created_at=report.created_at, previewable=report.mime_type == 'text/html'))
                edges.extend(dict(source='report:' + artifact_id, target='analysis:' + item['analysis_id'],
                                  relation='derived_from') for item in evidence if item['release_id'] in releases
                             and any(metric['id'] == metric_id for metric in item['metrics']))
        except StoreError:
            continue
    return dict(items=versions, edges=edges, scanned=len(scanned), complete=len(tasks) <= 50,
                projected=sum(task['task_id'] in projection for task in scanned),
                definition_release=graph['release_id'])


def lineage_path(session_id):
    from src.storage import identifier
    return 'state/indexes/semantic-lineage/' + identifier(session_id) + '.json'


def project_delivery(store, record):
    deliveries = (record.get('result') or {}).get('report_ids') or []
    if record['status'] != 'succeeded' or not deliveries or 'olist' not in record['spec']['database_source_ids']:
        return
    store.get_session(record['session_id'])
    path = lineage_path(record['session_id'])
    with store.lock:
        projection = store.read_json(path, {})
        projection[record['task_id']] = deliveries
        store.write_json(path, projection)


def rebuild_lineage(store, session_id):
    store.get_session(session_id)
    SemanticGovernance(store).require_visible()
    with store.lock:
        projection = {
            task['task_id']: task['result']['report_ids'] for task in store.list_tasks()
            if task['session_id'] == session_id and task['status'] == 'succeeded'
            and 'olist' in task['spec'].get('database_source_ids', []) and (task.get('result') or {}).get('report_ids')
        }
        store.write_json(lineage_path(session_id), projection)
    return len(projection)
