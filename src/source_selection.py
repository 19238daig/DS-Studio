"""Select and freeze task inputs before any Agent can read data."""
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
from time import perf_counter
from zoneinfo import ZoneInfo

from src.database import DatabaseService
from src.platform_db import workspace_context
from src.schemas import ResolvedSource, SourceChoice, SourceResolution, new_id
from src.semantic import match_metric_question
from src.semantic_catalog import digest, metric_definitions
from src.semantic_files import wine_bundle, wine_question
from src.semantic_governance import SemanticGovernance
from src.storage import StoreError


DOC_TYPES = {'.md', '.txt', '.html', '.htm'}
DATA_QUESTION = re.compile(
    r'分析|数据|表格|报告|统计|销量|销售额|营收|排名|均值|平均|成交额|增长|订单|支付|客户|'
    r'葡萄酒|退款|政策|制度|规则|规范|文件|知识库|文档|多少|总额|明细|分布|趋势|占比|数量|收入|查询|'
    r'库存|薪酬|薪资|工资|员工|运费|复购|评分|履约|pH|olist|top\s*\d+', re.I)
AMBIGUOUS_SALES = re.compile(r'(?:(?:请问|帮我|请)?(?:按地区|按州)?(?:看|统计|查|比较)?)'
                             r'(?:销售额|营收)(?:是多少|怎么样|多少)?[？?。！!]*')
CATALOG_ALIASES = {
    '员工': ('emp','employee','employees','职工'), '薪资': ('salary','payroll','薪酬','工资'),
    '库存': ('inventory','stock'), '客户': ('customer','customers'),
    '订单': ('order','orders'), '卖家': ('seller','sellers'), '评分': ('rating','score'),
    '运费': ('freight',), '营收': ('revenue','销售额'),
}
RANK_REPORT = re.compile(
    r'(?:请|帮我)?(?:生成|制作)(\d{4})年(?:olist)?(?:各|按)客户(?:所在)?州'
    r'(?:已交付)?商品(?:成交额|销售额|gmv)(?:的)?top(\d{1,2})(?:排名)?(?:html)?报告', re.I)


@dataclass
class Selection:
    reason: str
    files: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    tables: dict[str, list[str]] = field(default_factory=dict)
    question: str | None = None
    options: list[dict] = field(default_factory=list)
    query: dict | None = None
    file_domain: dict | None = None


def enabled(settings, scope=None):
    workspaces = {name.strip() for name in settings.auto_source_workspaces.split(',') if name.strip()}
    return settings.auto_source_enabled and (not workspaces or (scope or {}).get('id', 'default') in workspaces)


def current_scope(store, task):
    """Workers may have queued for a while. Recheck the original submitter."""
    scope = workspace_context.get()
    if not store.platform:
        return scope
    actor = task.constraints.get('source_actor_id')
    if not scope or not actor:
        raise StoreError('此任务缺少当前工作空间的提交身份。', 403, 'source_actor_required')
    membership = next((m for m in store.platform.workspaces(actor) if m['id'] == scope['id']), None)
    if not membership or membership['role'] == 'viewer':
        raise StoreError('当前账号已没有在这个工作空间提交分析的权限。', 403, 'source_access_changed')
    return membership


def choices_for_files(entries):
    return [dict(id=new_id(), label=f"{entry['name']} · {'知识库' if entry['source'] == 'kb' else '本会话文件'}"
                 f" · {entry['hash'][:8]}", file_id=entry['file_id'], file_hash=entry['hash']) for entry in entries[:3]]


def _metric_tables(metrics, text):
    tables = {table for metric in metrics for table in metric['tables']}
    if any(term in text for term in ('客户州', '客户所在州', '按地区', '客户地区')) or re.search(r'[a-z]{2}州', text):
        tables.add('olist.customers')
    return sorted(tables)


def _catalog_terms(text):
    """Require a word or a CJK bigram; one shared character is weak evidence."""
    text = re.sub(r'生成|制作|一个|一份|报告|分析|数据|统计|查询|请问|帮我|多少|情况|分布|示例|文件|表格', ' ', text.casefold())
    terms=set(re.findall(r'[a-z][a-z0-9_]+',text))
    terms.update(part for term in list(terms) for part in term.split('_') if len(part)>1)
    for word in re.findall(r'[\u4e00-\u9fff]+',text):
        terms.update(word[i:i+2] for i in range(len(word)-1))
    terms.update(label for label,aliases in CATALOG_ALIASES.items() if terms.intersection(aliases))
    return terms


def _file_candidates(store, task, files, max_items=6):
    from src.knowledge_index import KnowledgeIndex
    from src.retrieval import bm25_scores, tokenize
    index = KnowledgeIndex(store)
    manifest = store.read_json(index.manifest_path(), {})
    hashes = {item['file_id']: item['hash'] for item in files}
    text_scores = {}
    terms = set(tokenize(task.request))
    for chunk in manifest.get('chunks', []):
        if hashes.get(chunk['file_id']) != chunk['hash'] or not chunk.get('location', '').startswith('paragraph '):
            continue
        tokens = set(tokenize(chunk['text'][:1500]))
        text_scores[chunk['file_id']] = max(text_scores.get(chunk['file_id'], 0), len(terms & tokens))
    summaries = []
    for item in files:
        profiles = item.get('profiles') or ([item['profile']] if item.get('profile') else [])
        columns = list(dict.fromkeys(col for p in profiles for col in p['columns']))
        relative=Path(item.get('relative_path') or item['name'])
        title = str(relative.with_suffix('')) if item['source']=='kb' else Path(item['name']).stem
        sheets=[p.get('sheet_or_table') or '' for p in profiles]
        summaries.append((item, columns, ' '.join([title,*sheets,*columns])))
    scores = bm25_scores(task.request, [text for _, _, text in summaries])
    terms=_catalog_terms(task.request)
    ranked = sorted(((len(terms & _catalog_terms(summary)),score + min(text_scores.get(item['file_id'], 0), 5) * .2, item, columns)
                     for score, (item, columns, summary) in zip(scores, summaries)),
                    key=lambda row: (-row[0],-row[1],row[2]['name'],row[2]['file_id']))
    return [dict(id=item['file_id'],name=item['name'],kind=_file_kind(item),columns=columns[:16],overlap=overlap,score=score)
            for overlap,score,item,columns in ranked][:max_items]


def _catalog_selection(task, store, files, databases, event, budget):
    from src.source_router_model import route_model
    terms=_catalog_terms(task.request)
    candidates=_file_candidates(store,task,files)
    db=DatabaseService(store)
    for sid,entry in databases.items():
        try:
            tables=db.catalog(sid)['tables']
        except StoreError as exc:
            event('source_catalog_unavailable','无法读取候选库的授权目录',source_id=sid,error_type=exc.code)
            continue
        if not tables:
            continue
        summaries=[]
        for table in tables:
            fields=' '.join(col['name'] for col in table['columns'])
            desc=f"{table['qualified_name']} {table['description']} {fields}"
            summaries.append((terms & _catalog_terms(desc),desc))
        summaries.sort(key=lambda item:-len(item[0]))
        matches=(terms & _catalog_terms(entry['name'])) | set().union(*(words for words,_ in summaries))
        candidates.append(dict(id='db:'+sid,name=entry['name'],kind='database',
            tables=[s[:280] for _,s in summaries[:4]],overlap=len(matches),score=0))
    def selection(item,reason):
        if item['kind']=='database':
            return Selection(reason,sources=[item['id'][3:]])
        return Selection(reason,files=[item['id']])
    supported=[c for c in candidates if c['overlap']]
    if re.search(r'(?:依据|根据|结合|参考|按照).*(?:制度|规定|规则|政策|口径)',task.request):
        documents=[c for c in supported if c['kind']=='document']
        datasets=[c for c in supported if c['kind']!='document']
        if len(documents)==len(datasets)==1:
            chosen=selection(datasets[0],'data_and_document')
            chosen.files.append(documents[0]['id'])
            return chosen
    if len(supported)==1:
        return selection(supported[0],'catalog_match')
    if supported:
        candidates=sorted(supported,key=lambda c:(-c['overlap'],-c['score']))
    # Equal, evidence-backed matches need a source decision. Without lexical
    # evidence the model can still map business language to a schema or filename.
    tied=(len(supported)>1 and candidates[0]['overlap']==candidates[1]['overlap'] and
          (candidates[0]['kind']=='database' or candidates[1]['kind']=='database'
           or candidates[0]['score']<=candidates[1]['score']*1.15))
    if candidates and not tied:
        metadata=[{k:v for k,v in c.items() if k not in {'score','overlap'}} for c in candidates]
        selected=route_model(store.settings,task.request,metadata,event,budget=budget)
        item=next((c for c in candidates if c['id']==selected),None)
        if item:
            return selection(item,'catalog_model')
    relevant=[c for c in candidates if c['overlap'] or c['score']>0]
    if relevant:
        by_id={f['file_id']:f for f in files}
        options=[dict(id=new_id(),label=c['name']+' · PostgreSQL',source_id=c['id'][3:])
                 if c['kind']=='database' else choices_for_files([by_id[c['id']]])[0] for c in relevant[:3]]
        return Selection('ambiguous_candidates',question='请确认这次要使用的来源。',options=options)
    return Selection('missing_source',question='当前资料不足以确定来源。请补充业务名称、字段或相关文件。')


def _file_kind(entry):
    extension = Path(entry['name']).suffix.lower()
    return 'document' if extension in {'.md', '.txt'} or (extension in DOC_TYPES and entry['source'] == 'kb') else 'dataset'


def _choose(task, store, files, available_databases, event, budget=None):
    mode = task.constraints['source_mode']
    if mode == 'none':
        question = '本轮设置为不用数据。若要查询数据或生成有来源的报告，请切换到自动选择或手动限定。'
        return Selection('no_data_mode', question=question if task.expected_outputs or DATA_QUESTION.search(task.request) else None)
    plan = task.constraints.get('agentic_report')
    if plan:
        from src.semantic_query import SemanticQuery, compile_query
        bundle = SemanticGovernance(store).active() if 'olist' in available_databases else None
        if not bundle or digest(bundle) != plan['bundle_sha256']:
            return Selection('memory_source_changed', question='Olist 数据授权或指标口径已变化，请重新提交报告问题。')
        query = SemanticQuery.model_validate(plan['query'])
        return Selection('regional_review', sources=['olist'], tables={'olist': compile_query(query, bundle)['tables']},
                         query=query.model_dump(mode='json'))
    if not (task.database_source_ids or task.analysis_ids or task.expected_outputs or task.constraints.get('report_revision')):
        auto = mode=='auto' and enabled(store.settings, workspace_context.get()) and not task.constraints.get('source_files_explicit')
        if auto or task.file_ids:
            from src.file_domains import resolve_contract
            allowed = [store.get_file(fid,task.session_id) for fid in task.file_ids] if task.file_ids else files
            contract = resolve_contract(store,task.request,allowed)
            if contract:
                chosen,binding,question = contract
                return Selection('file_domain',files=chosen,file_domain=binding,question=question)
    if task.file_ids or task.database_source_ids or task.analysis_ids:
        label = wine_question(task.request)
        if label and not task.analysis_ids:
            expected = wine_bundle()['bindings'][label]
            if (len(task.file_ids) != 1 or task.database_source_ids
                    or store.get_file(task.file_ids[0], task.session_id)['name'] != expected):
                return Selection('scope_mismatch', question='本轮限定的数据和葡萄酒问题不匹配。请选择对应的数据文件或切换到自动选择。')
        return Selection('inherited_evidence' if task.analysis_ids else 'explicit_scope',
                         task.file_ids, task.database_source_ids, task.database_tables)
    if mode == 'manual' or not enabled(store.settings, workspace_context.get()):
        needs_data = bool(task.expected_outputs or DATA_QUESTION.search(task.request))
        return Selection('manual_scope', question='当前没有选择数据。请选择文件或数据库，或切换到自动选择。' if needs_data else None)
    eligible_files = [] if task.constraints.get('source_files_explicit') else files
    if task.constraints.get('database_sources_explicit') or task.constraints.get('database_tables_explicit'):
        available_databases = {}
    text = re.sub(r'\s+', '', task.request).casefold()
    generic = re.fullmatch(r'(?:请|请你|帮我|给我|请帮我)?(?:分析|统计|生成|做|制作|出)(?:一份|一个|一下)?(?:数据|分析|html|excel|的|报告)*[。！？?!]?',text)
    uploads=[item for item in eligible_files if item['source']!='kb']
    if generic and uploads:
        if len(uploads)==1:
            return Selection('session_upload',files=[uploads[0]['file_id']])
        return Selection('ambiguous_candidates',question='这份分析要使用本会话中的哪份文件？',
                         options=choices_for_files(uploads))
    if re.search(r'(?:不用|不使用|不要用|排除)(?:任何)?(?:数据库|postgresql)|只(?:用|使用|看|查)(?:知识库|文件|上传)',text):
        available_databases={}
    if re.search(r'只(?:用|使用|看|查)(?:数据库|postgresql)',text):
        eligible_files=[]
    elif re.search(r'只(?:用|使用|看|查)知识库',text):
        eligible_files=[item for item in eligible_files if item['source']=='kb']
    if re.search(r'跨(?:库|数据库|数据源)|不同(?:数据库|数据源)|多个(?:数据库|数据源)', text):
        return Selection('multi_source', question='这项任务需要多种数据。请明确每个来源及它们的关联，或先指定要分别分析的范围。')
    governance = SemanticGovernance(store)
    bundle = governance.active() if 'olist' in available_databases else None
    named_metrics = [m for m in metric_definitions(bundle) if any(name.casefold() in text for name in
                     [m['name'], *m.get('fast_query_aliases', [])])] if bundle else []
    if bundle and AMBIGUOUS_SALES.fullmatch(text):
        by_state = '地区' in text or '按州' in text
        return Selection('ambiguous_metric', question='这里的销售额指商品成交额还是支付额？' +
                         ('前者不含运费。当前支持按客户所在州分组。' if by_state else '商品成交额不含运费。'),
                         options=[dict(id=new_id(), label=label, request=label + ('按客户所在州分组' if by_state else '是多少？'))
                                  for label in ('已交付商品成交额', '已交付订单支付额')])
    binder = wine_bundle()['bindings']
    label = wine_question(task.request)
    if label:
        candidates = [item for item in eligible_files if item['name'] == binder[label] and item['source'] == 'kb']
        if len(candidates) == 1:
            return Selection('wine_metric', files=[candidates[0]['file_id']])
        return Selection('missing_source', question='当前没有可用于该葡萄酒指标的唯一数据源。请确认要使用的文件。',
                         options=choices_for_files(candidates) if len(candidates) > 1 else [])
    # Keep the dot in filenames and exclude negative clauses.
    filename_clauses = re.split(r'[，,。！!？?；;\n]|而是|但是', task.request.casefold())
    negative=[clause for clause in filename_clauses if re.search(r'不要用|不用|不使用|排除|不要读取',clause)]
    affirmative = ' '.join(clause for clause in filename_clauses if clause not in negative)
    eligible_files=[item for item in eligible_files if not any(
        item['name'].casefold() in clause or Path(item['name']).stem.casefold() in clause for clause in negative)]
    if re.search(r'(?:本次|刚刚?|刚才|我|本会话)(?:新)?上传的',affirmative):
        eligible_files=[item for item in eligible_files if item['source']!='kb']
        available_databases={}
        bundle=None
        named_metrics=[]
        if len(eligible_files)==1 and not re.search(r'\.(?:csv|xlsx?|html?|md|txt)',affirmative):
            return Selection('session_upload',files=[eligible_files[0]['file_id']])
    def file_pattern(name):
        return r'(?<![a-z0-9_.-])'+re.escape(name.casefold())+r'(?![a-z0-9_])'
    named_files = [item for item in eligible_files if re.search(file_pattern(item['name']),affirmative)]
    remaining=affirmative
    for name in sorted({item['name'] for item in named_files},key=len,reverse=True):
        remaining=re.sub(file_pattern(name),' ',remaining)
    if re.search(r'\.(?:csv|xlsx?|html?|md|txt)(?![a-z0-9_])',remaining):
        return Selection('missing_source', question='当前没有找到问题中指定的可用文件。请确认文件或上传后重试。')
    if not named_files:
        def mentions_stem(item):
            stem=Path(item['name']).stem.casefold()
            alias=re.sub(r'(?:项目数据|数据表|数据集|数据|明细表)$','',stem)
            # Short Latin IDs need word boundaries (EU must not match revenue).
            for name in (stem,alias):
                if len(name)>=2 and _catalog_terms(name):
                    if re.fullmatch(r'[a-z0-9_ .-]+',name):
                        if re.search(r'(?<![a-z0-9_])'+re.escape(name)+r'(?![a-z0-9_])',affirmative):
                            return True
                    elif name in affirmative:
                        return True
            return False
        named_files=[item for item in eligible_files if mentions_stem(item)]
    if named_files:
        if len({item['name'].casefold() for item in named_files}) != len(named_files):
            return Selection('ambiguous_file', question='找到多个同名文件，请确认这一轮使用哪个版本。',
                             options=choices_for_files(named_files))
        has_policy_pair=len(named_files)==2 and {_file_kind(item) for item in named_files}=={'dataset','document'}
        if len(named_files) > 1 and not (re.search(r'对比|比较|分别', task.request)
                or has_policy_pair and re.search(r'根据|依据|参考|结合|按照',text)):
            return Selection('multi_source', question='这项分析需要使用哪份文件？跨来源汇总需要先确认数据关系。',
                             options=choices_for_files(named_files))
        file_ids = [item['file_id'] for item in named_files]
        if (named_metrics and all(_file_kind(item) == 'document' for item in named_files)
                and re.search(r'根据|依据|按|参考|结合', text)):
            return Selection('data_and_document', files=file_ids, sources=['olist'],
                             tables={'olist': _metric_tables(named_metrics, text)})
        return Selection('named_file', files=file_ids)
    if bundle:
        reference = datetime.now(ZoneInfo(bundle['ontology']['timezone'])).date()
        review = re.fullmatch(r'(?:生成)?(\d{4})年olist区域经营复盘(?:报告)?[。？?]?', text)
        if review and task.expected_outputs in ([], ['html']) and 1900 <= int(review[1]) <= 9998:
            from src.semantic_query import SemanticQuery, compile_query
            year = int(review[1])
            query = SemanticQuery(metric_ids=['delivered_item_gmv','delivered_payment_total','delivered_freight_total'],
                dimensions=['customer_state'], start_date=f'{year}-01-01', end_date=f'{year+1}-01-01',
                order_by='delivered_item_gmv', limit=5)
            return Selection('regional_review', sources=['olist'], tables={'olist': compile_query(query,bundle)['tables']},
                             query=query.model_dump(mode='json'))
        exact = match_metric_question(task.model_copy(update={'database_source_ids': ['olist']}), bundle, reference)
        if exact:
            tables = _metric_tables([bundle['metrics'][exact['metric_id']]], text)
            return Selection('approved_metric', sources=['olist'], tables={'olist': tables})
        ranked = RANK_REPORT.fullmatch(text.rstrip('。！？?!'))
        if ranked and task.expected_outputs in ([], ['html']):
            year, limit = map(int, ranked.groups())
            if 1900 <= year <= 9998 and 1 <= limit <= 50:
                from src.semantic_query import SemanticQuery, compile_query
                query = SemanticQuery(metric_ids=['delivered_item_gmv'], dimensions=['customer_state'],
                    start_date=f'{year}-01-01', end_date=f'{year+1}-01-01', order_by='delivered_item_gmv', limit=limit)
                return Selection('approved_report', sources=['olist'],
                    tables={'olist': compile_query(query, bundle)['tables']}, query=query.model_dump(mode='json'))
        if named_metrics and not re.search(r'和文件|与文件|根据.*规则|结合.*(?:知识库|文档)|不用数据库|不使用数据库', text):
            return Selection('approved_domain', sources=['olist'], tables={'olist': _metric_tables(named_metrics, text)})
    if 'sellers_restricted' in available_databases and re.search(r'olist卖家[（(]受限[）)]|受限卖家库', text):
        return Selection('named_database', sources=['sellers_restricted'], tables={'sellers_restricted': ['olist.sellers']})
    if bundle and 'olist电商分析' in text and not re.search(r'不用数据库|不使用数据库', text):
        return Selection('named_database', sources=['olist'])
    if 'olist' in text and not bundle:
        return Selection('missing_source', question='当前没有可用于该业务查询的数据来源。请检查工作空间授权或调整问题。')
    if not task.expected_outputs and not DATA_QUESTION.search(task.request):
        return Selection('conversation')
    return _catalog_selection(task,store,eligible_files,available_databases,event,budget)


def _snapshot_files(store, task, file_ids):
    if len(file_ids) > store.settings.max_files_per_task:
        raise StoreError('自动选中的文件超过单任务上限。', 422, 'file_limit')
    records = [store.get_file(fid, task.session_id) for fid in file_ids]
    if sum(item['size'] for item in records) > store.settings.max_task_input_bytes:
        raise StoreError('选中的数据超过单任务输入大小。', 413, 'size_limit')
    for item in records:
        store.resolve_file(item['file_id'], task.session_id)
    return records


def verify_bound(store, task, *, files=False):
    bound = task.constraints.get('bound_sources')
    if bound is None:
        return
    scope = current_scope(store, task)
    if scope is not None and not set(task.database_source_ids) <= set(scope['sources']):
        raise StoreError('所选数据来源的授权已变化，请重新提交。', 403, 'source_access_changed')
    if (bound['database_tables'] != task.database_tables or set(bound['database']) != set(task.database_source_ids)
            or set(bound['files']) != set(task.file_ids)):
        raise StoreError('已锁定的任务数据范围已变化。', 409, 'source_selection_changed')
    if files:
        records = _snapshot_files(store, task, task.file_ids)
        if any(item['hash'] != bound['files'][item['file_id']] for item in records):
            raise StoreError('所用文件版本已变化，请重新选择。', 409, 'source_selection_changed')


def resolve_sources(task, store, event, cancel_check, *, budget=None):
    started = perf_counter()
    if task.constraints.get('bound_sources'):
        verify_bound(store, task, files=True)
        return task, None
    scope = current_scope(store, task)
    saved_scope = workspace_context.set(scope)
    try:
        db = DatabaseService(store)
        available = {item['source_id']: item for item in db.list_sources() if item['configured']}
        listed = store.list_files(task.session_id) if task.constraints['source_mode'] == 'auto' else []
        selection = _choose(task, store, listed, available, event, budget)
        if cancel_check():
            raise InterruptedError('Source selection cancelled')
        if selection.question:
            updated = task.model_copy(update={'constraints': {**task.constraints, 'source_options': selection.options}})
            resolution = SourceResolution(mode=task.constraints['source_mode'], status='needs_input', reason=selection.reason,
                choices=[SourceChoice(id=item['id'], label=item['label']) for item in selection.options],
                elapsed_ms=round((perf_counter() - started) * 1000, 2))
        else:
            if not set(selection.sources) <= set(available):
                raise StoreError('当前未获所选数据库来源的执行授权。', 403, 'source_access_changed')
            from src.services import Services
            sources, tables, catalogs = Services(store).database_selection(selection.sources, selection.tables)
            tables = {source: tables.get(source, [t['qualified_name'] for t in catalogs[source]['tables']]) for source in sources}
            records = _snapshot_files(store, task, selection.files)
            frozen = dict(files={item['file_id']: item['hash'] for item in records},
                          database={key: val['scope_fingerprint'] for key, val in catalogs.items()},
                          database_tables=tables, permission_sha256=digest(scope or {}),
                          reference_date=datetime.now(ZoneInfo('America/Sao_Paulo')).date().isoformat())
            previous = task.constraints.get('source_retry_selection')
            if previous and any(previous.get(key) != frozen[key] for key in ('files', 'database', 'database_tables')):
                raise StoreError('重试时发现来源版本发生变化，请重新提交问题。', 409, 'source_selection_changed')
            if previous and previous.get('file_domain') != selection.file_domain:
                raise StoreError('重试时制度口径已变化，请重新提交问题。',409,'source_selection_changed')
            constraints = {**task.constraints, 'bound_sources': frozen}
            if selection.file_domain:
                constraints['file_domain'] = selection.file_domain
            if previous and previous.get('semantic_request'):
                constraints['semantic_request'] = previous['semantic_request']
            elif selection.query:
                constraints['semantic_request'] = {'query': selection.query, 'html_report': True}
            updated = task.model_copy(update={'file_ids': selection.files, 'database_source_ids': sources,
                'database_tables': tables, 'constraints': constraints})
            proof = [ResolvedSource(id=item['file_id'], name=item['name'], kind=_file_kind(item)) for item in records]
            proof.extend(ResolvedSource(id=source, name=available[source]['name'], kind='database',
                                       tables=tables.get(source, [])) for source in sources)
            resolution = SourceResolution(mode=task.constraints['source_mode'], status='selected' if proof else 'no_data',
                reason=selection.reason, sources=proof, elapsed_ms=round((perf_counter() - started) * 1000, 2))
        with store.lock:
            if cancel_check():
                raise InterruptedError('Source selection cancelled')
            if not selection.question:
                verify_bound(store, updated)
                governance = SemanticGovernance(store)
                if updated.constraints.get('semantic_release'):
                    governance.task_bundle(updated, check_actor=True)
                else:
                    updated = governance.pin(updated, submitter_id=task.constraints.get('source_actor_id'))
                release = updated.constraints.get('semantic_release', {}).get('id')
                previous = task.constraints.get('source_retry_selection')
                if previous:
                    old_release = previous.get('semantic_release') or {}
                    new_release = updated.constraints.get('semantic_release') or {}
                    if any(old_release.get(key) != new_release.get(key) for key in ('id', 'sha256')):
                        raise StoreError('重试时发现口径版本已变化，请明确提交一次新查询。', 409, 'source_selection_changed')
                if release:
                    resolution.release_id = release
            resolution.elapsed_ms = round((perf_counter() - started) * 1000, 2)
            store.update_task(task.task_id, spec=updated.model_dump(), source_resolution=resolution.model_dump())
    finally:
        workspace_context.reset(saved_scope)
    event('source_resolved', '已完成本轮来源判断', status=resolution.status, reason=resolution.reason,
          elapsed_ms=resolution.elapsed_ms, source_count=len(resolution.sources))
    return updated, selection.question
