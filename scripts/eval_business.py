"""Authenticated, opt-in real Olist acceptance. Calls configured LLMs; never pushes Git.

Run: .venv/Scripts/python.exe scripts/eval_business.py [--only orders,sp-orders]
Use --with-report for real HTML + two follow-up revisions. Oracle SQL is only
sent to the independent read-only DB connection, never included in prompts.
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from src.business_evals import LiveClient,publish,score_report,score_scalar
from src.config import get_settings
from src.database.connection import connect,TABLES,VIEWS
from src.database.policy import validate_sql
from src.schemas import utcnow,new_id
from src.storage import Store
from src.build_info import source_fingerprint


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base',default='http://127.0.0.1:8000')
    parser.add_argument('--only',default='')
    parser.add_argument('--with-report',action='store_true')
    parser.add_argument('--timeout',type=int,default=480)
    args=parser.parse_args()
    settings=get_settings()
    root=settings.root
    suite_path=root/'config/benchmarks/olist-business-v1.json'
    suite=json.loads(suite_path.read_text(encoding='utf8'))
    selected=set(filter(None,args.only.split(',')))
    cases=[c for c in suite['cases'] if not selected or c['id'] in selected]
    if selected-{c['id'] for c in cases}: raise SystemExit('Unknown case IDs')
    report=dict(version=suite['version'],run_id=new_id(),created_at=utcnow(),
        suite_sha256=hashlib.sha256(suite_path.read_bytes()).hexdigest(),
        models=dict(main=settings.main_model,analyst=settings.analyst_model,report=settings.report_model),
        scope='real_readonly_olist_end_to_end',cases=[],total=0,passed=0,
        code_sha256=source_fingerprint())
    folder=root/'.runtime'/'business-evaluations'/report['run_id']
    folder.mkdir(parents=True)
    client=LiveClient(args.base,root)
    client.login()
    worker=client.request('health')['worker']
    if worker.get('warm_executor') and worker.get('implementation_sha256')!=report['code_sha256']:
        raise SystemExit('运行中的Worker与当前实现不一致，请等待热执行器更新或重启后再验收。')
    me=client.request('auth/me')
    from src.platform_db import workspace_context,actor_context
    scope_token=workspace_context.set(me.get('workspace'))
    actor_token=actor_context.set(me.get('user'))
    try:
        # All reference values are independently computed in one read-only snapshot.
        oracle={}
        with connect(settings,'olist') as conn,conn.transaction():
            conn.execute("SELECT set_config('statement_timeout','30000',true)")
            for case in cases+([dict(id='regional-report',sql=suite['report']['sql'])] if args.with_report else []):
                validate_sql(case['sql'],{'olist.'+t for t in TABLES+VIEWS},params_count=0)
                oracle[case['id']]=conn.execute(case['sql']).fetchall()
            report['database_snapshot']=dict(zip(['database','snapshot'],conn.execute('SELECT current_database(),pg_current_snapshot()::text').fetchone()))
        sid=client.request('sessions',{'title':'真实业务验收 · '+report['created_at'][:19]})['session_id']
        report['session_id']=sid

        def save(case,task,events,latency,expected,failures):
            row=dict(id=case['id'],request=case['request'],task_id=task['task_id'],status=task['status'],
                answer=task.get('final_response'),expected=expected,passed=not failures,failures=failures,
                latency_seconds=latency,telemetry=task.get('telemetry'),
                tool_errors=sum(e['type']=='tool_error' for e in events),
                first_model_chunk_seconds=next((e.get('duration_seconds') for e in events if e['type']=='model_first_chunk'),None))
            report['cases'].append(row)
            report.update(total=len(report['cases']),passed=sum(r['passed'] for r in report['cases']))
            for suffix,data in [('task',task),('events',events)]:
                (folder/(case['id']+'-'+suffix+'.json')).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8')
            (folder/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf8')
            print(json.dumps({k:row[k] for k in ['id','passed','latency_seconds','failures']},ensure_ascii=True),flush=True)

        for case in cases:
            expected=list(oracle[case['id']][0])
            task,events,latency=client.run(sid,{'content':case['request'],'database_source_ids':['olist']},args.timeout)
            failures=score_scalar(task,expected)
            if case.get('agent_required') and (task.get('result') or {}).get('execution_mode')=='catalog_metric':
                failures.append('附加筛选被错误送入固定口径路径')
            save(case,task,events,latency,expected,failures)
        if args.with_report:
            case=suite['report']
            expected=oracle['regional-report']
            previous=None
            originals={}
            for scenario in [dict(case,id='regional-report'),*case['edits']]:
                payload={'content':scenario['request'],'database_source_ids':['olist'],'expected_outputs':['html']}
                if previous: payload['base_report_id']=previous['artifact_id']
                task,events,latency=client.run(sid,payload,args.timeout)
                failures=[]
                html=next((a for a in client.artifacts(task) if a['kind']=='report' and a['name'].endswith('.html')),None)
                if task['status']!='succeeded' or html is None:
                    failures.append('HTML报告未成功交付：'+str(task.get('error') or task.get('status')))
                else:
                    raw=client.download(html)
                    (folder/(scenario['id']+'.html')).write_bytes(raw)
                    failures+=score_report(raw,expected,scenario['top_n'],quality_absent=scenario.get('quality_absent',False))
                    if previous:
                        session=client.request('sessions/'+sid)
                        versions=session.get('reports',session.get('report_versions',[]))
                        if any(client.download(a)!=content for a,content in originals.values()):
                            failures.append('原报告版本被修改')
                        if any(e['type']=='sql_started' for e in events): failures.append('纯报告修改重复查询数据库')
                    originals[html['artifact_id']]=(html,raw)
                    previous=html
                save(scenario,task,events,latency,[[str(x) for x in r] for r in expected[:scenario['top_n']]],failures)
        if source_fingerprint()!=report['code_sha256']:
            raise RuntimeError('验收期间源代码发生变化；部分结果已保留但不发布为可比成绩。请固定代码后重跑。')
        report['finished_at']=utcnow()
        report=json.loads(json.dumps(report,ensure_ascii=False,default=str))
        report['evidence_task_id']=publish(Store(settings),sid,report)
        (folder/'result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding='utf8')
        print(json.dumps({'passed':report['passed'],'total':report['total'],'session_id':sid,'evidence':str(folder/'result.json')}),flush=True)
    finally:
        workspace_context.reset(scope_token)
        actor_context.reset(actor_token)
        client.client.close()
    if report['passed']!=report['total']: raise SystemExit(1)


if __name__=='__main__': main()
