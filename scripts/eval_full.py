"""Budgeted three/five/seven-role live comparison on synthetic business cases.

No original data/credentials are sent to the model. SQL uses a private native
cluster, outputs remain in .runtime. --live is required for model requests.
"""
import argparse
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.acceptance_suite import business_cases, regional_workflow_case
from src.config import get_settings, Settings
from src.schemas import TaskSpec, MessageRequest, new_id, utcnow
from src.storage import Store
from src.workflows.budget import WorkflowBudget
from src.build_info import source_fingerprint


def prepare(store, case, sid):
    from src.data import DataService
    files = []
    if 'values' in case:
        import csv
        path = store.root/'KB'/'sales.csv'
        with path.open('w',encoding='utf-8',newline='') as stream:
            writer=csv.writer(stream);writer.writerow(['amount']);writer.writerows([[v] for v in case['values']])
        fid = store.register_file(path,path.name,None,source='kb')['file_id']
        profiles = [p.model_dump() for p in DataService(store).profiles(fid,sid)]
        store.update_file_metadata(fid,sid,profiles=profiles,profile=profiles[0],profile_status='ready')
        files=[fid]
    if case.get('fact'):
        path=store.root/'KB'/'rules.md'
        path.write_text(case['fact'],encoding='utf-8')
        rule = store.register_file(path,path.name,None,source='kb')
        if case['category']=='policy_sql_report':
            files.append(rule['file_id'])
        from src.knowledge_index import KnowledgeIndex
        KnowledgeIndex(store).refresh(sid)
    return files


def score(store, task, result, case, expected):
    from bs4 import BeautifulSoup
    from src.business_evals import numbers, score_scalar
    from decimal import Decimal
    failures=[]
    answer = result.get('final_response') or ''
    if case['category']=='clarification':
        concepts = case.get('required_concepts', [])
        if result['status'] != 'waiting_user' or not concepts:
            return ['未按预期请求澄清或缺少判分依据']
        return ['缺少澄清项：' + group[0] for group in concepts if not any(word in answer for word in group)]
    if result['status']!='completed':
        failures.append('任务状态：'+result['status'])
    metrics={}
    analyses=[store.get_analysis(aid,task.session_id) for aid in result.get('analysis_ids',[])]
    for analysis in analyses:
        metrics.update(analysis.metrics)
    if case['category']=='policy_sql_report':
        for year,value in expected.items():
            if not matches_metric(metrics.get('freight_pct_'+str(year)), value,.005):
                failures.append(f'{year} 年运费占比与独立 SQL 不一致')
        reports = result.get('report_ids') or []
        if not reports:
            return failures + ['未交付跨源复盘报告']
        html=BeautifulSoup(store.resolve_artifact(reports[0]).read_bytes(),'html.parser')
        conclusion=html.select_one('.report-conclusion')
        visible=conclusion.get_text(' ',strip=True) if conclusion else ''
        if not all(str(year) in visible for year in expected) or not all(
                any(matches_metric(n,value,.005) for n in numbers(visible)) for value in expected.values()):
            failures.append('可见结论缺少年份或正确占比')
        if not any(s in visible for s in ('持平','相同','未变化','无变化','不变','一致')):
            failures.append('跨年度判断未说明两年占比持平')
        if '2025-B' not in html.get_text() or '第3条' not in ''.join(html.get_text().split()):
            failures.append('缺少适用制度版本和条款')
        if not any(store.get_file(ref['file_id'],task.session_id)['name']=='rules.md'
                   for ref in result.get('references',[]) if ref.get('file_id') in task.file_ids):
            failures.append('缺少本轮检索的制度证据')
    elif case['category']=='sql':
        key = case['metric']
        contract = case['oracle_contract']
        if key not in metrics or not matches_metric(metrics[key], expected, contract['tolerance']):
            failures.append('目标指标与独立 SQL 真值不符：' + key)
        if not any(sql_evidence_matches(store,a,case,expected) for a in analyses):
            failures.append('目标指标未绑定本次只读查询的单行结果：'+key)
        failures.extend(score_scalar(dict(status='succeeded', final_response=answer), [expected]))
        if expected is not None and contract['unit'].startswith('BRL'):
            import re
            if not re.search(r'BRL|R\$|雷亚尔',answer,re.I) or re.search(r'美元|人民币|USD|CNY',answer,re.I):
                failures.append('可见结论缺少或混用了指定币种 BRL')
    else:
        for key,value in case.get('metrics',{}).items():
            aliases={'amount_sum':['total_amount','amount_total','sum_amount'],
                'amount_std':['amount_sample_std_ddof1','sample_std','std_sample'],
                'amount_mean':['mean_amount','amount_avg']}
            actual=next((metrics[name] for name in [key,*aliases.get(key,[])] if name in metrics),None)
            if not matches_metric(actual, value, max(1e-8,abs(float(value))*1e-8)):
                failures.append('指标不符：'+key)
            if case['category'] != 'report' and not any(abs(n-Decimal(str(value))) <= Decimal('.005') for n in numbers(answer)):
                failures.append('最终回答缺少指标值：'+key)
    if case.get('expect_text') and case['expect_text'] not in result.get('final_response',''):
        failures.append('回答缺少业务知识口径')
    if case['category']=='report':
        reports=result.get('report_ids',[])
        if not reports:
            failures.append('未交付报告')
        else:
            raw=store.resolve_artifact(reports[0]).read_text(encoding='utf-8')
            soup = BeautifulSoup(raw, 'html.parser')
            heading = soup.find('h1')
            if not heading or heading.get_text(strip=True) != case['title']:
                failures.append('报告标题不符')
            conclusion = soup.select_one('.report-conclusion')
            values = numbers(conclusion.get_text(' ', strip=True)) if conclusion else []
            if any(not any(matches_metric(x, expected_value, .005) for x in values)
                   for expected_value in case['metrics'].values()):
                failures.append('报告可见结论缺少正确的指标值')
    return failures


def sql_evidence_matches(store, analysis, case, expected):
    import csv
    key=case['metric']
    definition=analysis.metric_definitions.get(key,{})
    contract=case['oracle_contract']
    if definition.get('source_id')!=contract['source_id'] or not definition.get('query_id'):
        return False
    for ref in analysis.db_refs:
        if (ref.get('source_id')!=contract['source_id'] or ref.get('query_id')!=definition['query_id']
                or not ref.get('result_artifact_id')):
            continue
        with store.resolve_artifact(ref['result_artifact_id']).open(encoding='utf-8-sig',newline='') as stream:
            rows=csv.DictReader(stream)
            row=next(rows,None)
            if row is not None and key in row and next(rows,None) is None:
                value=None if row[key]=='' else row[key]
                if matches_metric(value,expected,contract['tolerance']):
                    return True
    return False


def matches_metric(actual, expected, tolerance):
    if expected is None:
        return actual is None
    try:
        return not isinstance(actual, bool) and abs(float(actual) - float(expected)) <= tolerance
    except (OverflowError, ValueError, TypeError):
        return False


def score_title_revision(before, after, title):
    from bs4 import BeautifulSoup
    def content(raw):
        soup=BeautifulSoup(raw,'html.parser')
        main=soup.find('main')
        if not main or not main.find('h1'):
            return None,None
        heading=main.h1.get_text(strip=True)
        main.h1.decompose()
        for meta in main.select('header.report-header .meta'):
            meta.decompose()
        marks=[(mark.get('data-label'),mark.get('data-value')) for mark in main.select('[id*="dsmark_"]')]
        return heading,(main.get_text(' ',strip=True),[h.get('data-section') for h in main.select('h2')],marks)
    old_title,old_body=content(before)
    new_title,new_body=content(after)
    return old_title is not None and old_title!=new_title and new_title==title and old_body==new_body


def run_case(store, case, global_budget, variant, oracle, timeout):
    from src.agents import run_task
    from src.telemetry import summarize_task
    sid=store.new_session('Synthetic acceptance '+case['id'])['session_id']
    files=prepare(store,case,sid)
    expected=case.get('metrics')
    sql_case = case['category'] in ('sql','policy_sql_report')
    if sql_case:
        import psycopg
        with psycopg.connect(**oracle) as conn:
            cursor=conn.execute(case['sql'])
            expected=dict(cursor.fetchall()) if case['category']=='policy_sql_report' else cursor.fetchone()[0]
    task=TaskSpec(session_id=sid,request=case['request'],file_ids=files,
        database_source_ids=['olist'] if sql_case else [],
        expected_outputs=['html'] if case['category'] in ('report','policy_sql_report') else [],
        constraints={'force_workflow':case['category']!='clarification'})
    store.create_task(task)
    started=time.monotonic()
    local=WorkflowBudget(16,250000,128,parent=global_budget)
    def event(kind,message='',**kw):
        return store.add_event(task.task_id,kind,message,**kw)
    store.update_task(task.task_id,status='running',started_at=utcnow())
    try:
        result=run_task(task,store,event,lambda:time.monotonic()-started>timeout,budget=local)
    except Exception as exc:
        from src.secrets_text import redact_text
        result={'status':'failed','final_response':redact_text(exc,store.settings),'analysis_ids':[],'report_ids':[]}
    failures=score(store,task,result,case,expected)
    store.update_task(task.task_id,status='succeeded' if result['status']=='completed' else result['status'] if result['status']=='waiting_user' else 'failed',
        result=result,final_response=result.get('final_response'),finished_at=utcnow())
    if case.get('followup') and not failures:
        from src.services import Services
        report_id=result['report_ids'][0]
        old_hash=store.get_artifact(report_id).hash
        original=store.resolve_artifact(report_id).read_bytes()
        follow=Services(store).submit(sid,MessageRequest(content=case['followup'],file_ids=files,
            expected_outputs=['html'],base_report_id=report_id))
        follow_spec=TaskSpec.model_validate(follow['spec'])
        store.update_task(follow_spec.task_id,status='running',started_at=utcnow())
        try:
            follow_result=run_task(follow_spec,store,
                lambda k,message='',**kw:store.add_event(follow_spec.task_id,k,message,**kw),
                lambda:time.monotonic()-started>timeout*2,
                budget=WorkflowBudget(8,160000,64,parent=global_budget))
        except Exception:
            follow_result={'status':'failed','analysis_ids':[],'report_ids':[]}
        store.update_task(follow_spec.task_id,status='succeeded' if follow_result['status']=='completed' else 'failed',
            result=follow_result,finished_at=utcnow())
        if follow_result['status']!='completed' or not follow_result.get('report_ids'):
            failures.append('报告连续修订失败')
        else:
            raw=store.resolve_artifact(follow_result['report_ids'][0]).read_text(encoding='utf-8')
            if (not score_title_revision(original, raw, '修订后的经营分析') or
                    hashlib.sha256(store.resolve_artifact(report_id).read_bytes()).hexdigest()!=old_hash):
                failures.append('修订内容或原版保留失败')
    return dict(case_id=case['id'],family=case['family'],category=case['category'],split=case['split'],
        variant=variant,passed=not failures,failures=failures,task_id=task.task_id,
        latency_seconds=round(time.monotonic()-started,3),budget=local.snapshot(),
        telemetry=summarize_task(store.get_task(task.task_id),store.list_events(task.task_id),settings=store.settings))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--export-cases',type=Path)
    parser.add_argument('--only',default='metric-positive-sum,sql-gmv-1,file-positive-dispersion,rag-0,report-0,clarify-0')
    parser.add_argument('--variants',default='legacy,five,seven')
    parser.add_argument('--repetitions',type=int,default=1)
    parser.add_argument('--max-total-tokens',type=int,default=2000000)
    parser.add_argument('--initial-used-tokens',type=int,default=0)
    parser.add_argument('--timeout',type=int,default=300)
    args=parser.parse_args()
    cases=[*business_cases(),regional_workflow_case()]
    if args.export_cases:
        args.export_cases.write_text(json.dumps({'version':'business-v3','scope':'synthetic','cases':cases},ensure_ascii=False,indent=2),encoding='utf-8')
    if not args.live:
        print(f'Validated {len(cases)} synthetic cases. No model calls.')
        return
    variants=args.variants.split(',')
    if not set(variants)<={'legacy','five','seven'} or not 1<=args.repetitions<=3 or not 0<=args.initial_used_tokens<args.max_total_tokens:
        parser.error('Invalid variants, repetitions or shared budget')
    selected=set(args.only.split(',')) if args.only else {c['id'] for c in cases}
    cases=[c for c in cases if c['id'] in selected]
    if not cases: parser.error('No matching cases')
    root=ROOT/'.runtime'/'full-evaluations'/new_id()
    root.mkdir(parents=True)
    source=get_settings()
    global_budget=WorkflowBudget(10000,args.max_total_tokens,100000)
    global_budget.tokens=args.initial_used_tokens
    def persist_budget(snapshot):
        temporary=root/'budget.tmp'
        temporary.write_text(json.dumps(snapshot,indent=2),encoding='utf-8')
        temporary.replace(root/'budget.json')
    global_budget.on_change=persist_budget
    persist_budget(global_budget.snapshot())
    manifest=dict(run_id=root.name,started_at=utcnow(),implementation_fingerprint=source_fingerprint(),
        scoring_version='business-v3-bound-evidence',
        case_set_sha256=hashlib.sha256(json.dumps(cases,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
        models={p:getattr(source,p+'_model') for p in ['main','analyst','report']},
        specialist_models={p:getattr(source,p+'_model') for p in ['planner','retriever','sql_analyst','verifier']},
        model_options=dict(main_max_output_tokens=4096,analyst_max_output_tokens=8192,report_max_output_tokens=8192,
            main_temperature=source.main_temperature,analyst_temperature=source.analyst_temperature,
            report_temperature=source.report_temperature,analyst_enable_thinking=False,
            main_enable_thinking=source.main_enable_thinking,report_enable_thinking=source.report_enable_thinking),
        scope='live_synthetic_business',case_ids=[c['id'] for c in cases],variants=variants,
        total_token_cap=args.max_total_tokens,initial_used_tokens=args.initial_used_tokens,
        repetitions=args.repetitions,all_cases=len(business_cases())+1,prices='provider_overrides_or_unknown')
    (root/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    from src.eval_database import synthetic_postgres
    database=synthetic_postgres(root/'postgres') if any(c.get('sql') for c in cases) else nullcontext(({'db_enabled':False},None))
    rows=[]
    with database as (db_config,oracle):
        jobs=[(r,c,v) for r in range(args.repetitions) for c in cases for v in variants]
        random.Random(20261114).shuffle(jobs)
        stop_reason = None
        for r,case,variant in jobs:
            if (root/'STOP').exists():
                stop_reason = 'operator_stop'
                break
            if global_budget.tokens+30000>=global_budget.max_tokens:
                stop_reason = 'token_budget'
                break
            workspace=root/f'{r}-{case["id"]}-{variant}'
            values=source.model_dump()
            values.update(workspace=workspace,platform_enabled=False,**db_config,
                workflow_v2_enabled=variant!='legacy',workflow_role_profile='five' if variant=='five' else 'seven',
                workflow_checkpoint_backend='sqlite',embedding_backend='local',kb_background_indexing=False,
                model_streaming_enabled=False,main_max_output_tokens=4096,analyst_max_output_tokens=8192,
                report_max_output_tokens=8192,analyst_enable_thinking=False,workflow_timeout_seconds=args.timeout)
            store=Store(Settings(**values,_env_file=None))
            row=run_case(store,case,global_budget,variant,oracle,args.timeout)
            row['repetition']=r
            rows.append(row)
            with (root/'results.jsonl').open('a',encoding='utf-8') as stream:
                stream.write(json.dumps(row,ensure_ascii=False)+'\n')
            (root/'budget.json').write_text(json.dumps(global_budget.snapshot(),indent=2),encoding='utf-8')
            print(f'{variant}/{case["id"]}/{r}: {"PASS" if row["passed"] else "FAIL"}; total_tokens={global_budget.tokens}',flush=True)
    summary=dict(executed=len(rows),requested=len(jobs),passed=sum(x['passed'] for x in rows),
        implementation_fingerprint_end=source_fingerprint(),
        source_unchanged=manifest['implementation_fingerprint']==source_fingerprint(),
        budget=global_budget.snapshot(),not_run=len(jobs)-len(rows),stop_reason=stop_reason)
    (root/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    print(json.dumps(summary,indent=2)); print('Evidence directory:',root)


if __name__=='__main__':
    main()
