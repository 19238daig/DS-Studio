"""Initialize ONLY a newly provisioned synthetic demonstration database."""
import os
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from src.config import get_settings
from src.platform_db import MIGRATION, password_hash


def main():
    s=get_settings()
    if s.platform_db_host!='database' or s.platform_db_name!='studio':
        raise SystemExit('Demo initialization requires the isolated Compose database')
    with psycopg.connect(host='database',dbname='studio',user=s.db_admin_user,
            password=s.db_admin_password.get_secret_value()) as conn:
        conn.execute(MIGRATION)
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='ds_app'").fetchone():
            conn.execute(sql.SQL('CREATE ROLE ds_app LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE').format(
                sql.Literal(s.platform_db_password.get_secret_value())))
        conn.execute('GRANT USAGE ON SCHEMA ds_platform TO ds_app')
        conn.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA ds_platform TO ds_app')
        conn.execute("INSERT INTO ds_platform.workspaces VALUES ('default','Synthetic demonstration',%s) ON CONFLICT DO NOTHING",(Jsonb([]),))
        for username,role,admin,variable in [('demo_owner','owner',True,'DEMO_OWNER_PASSWORD'),('demo_viewer','viewer',False,'DEMO_VIEWER_PASSWORD')]:
            conn.execute('INSERT INTO ds_platform.users(id,username,password_hash,platform_admin) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                (username,username,password_hash(os.environ[variable]),admin))
            conn.execute("INSERT INTO ds_platform.memberships VALUES ('default',%s,%s) ON CONFLICT DO NOTHING",(username,role))
    from scripts.setup_checkpoints import setup
    setup(s)
    from src.storage import Store
    store=Store(s)
    if s.worker_mode=='leased':
        from src.leases import LeaseQueue
        LeaseQueue(store).verify_storage()
    sample=store.root/'KB'/'synthetic_sales.csv'
    if not sample.exists(): sample.write_text('month,amount\n2026-01,100\n2026-02,150\n2026-03,200\n',encoding='utf-8')
    store.refresh_kb()
    if not store.list_sessions(): store.new_session('Synthetic demonstration')
    if os.environ.get('DEMO_SKIP_SEED')!='1' and not any(t.get('kind')=='demo_seed' and t['status']=='succeeded' for t in store.list_tasks()):
        seed_report(store)
    for base,dirs,files in os.walk(store.root):
        os.chown(base,1000,1000)
        for name in files: os.chown(Path(base)/name,1000,1000)
    print('Isolated demo initialized. Credentials remain in the private demo environment file.')


def seed_report(store):
    """A reviewable deterministic demo, explicitly labelled as no model calls."""
    from src.agents import TaskRuntime
    from src.data import DataService
    from src.reporting import ReportService
    from src.schemas import TaskSpec,utcnow
    from src.workflows.budget import WorkflowBudget
    from src.workflows.contracts import PlanSpec,PlanNode,NodeResult
    from src.workflows.scheduler import WorkflowScheduler
    from src.workflows.verification import check_evidence
    sid=store.list_sessions()[0]['session_id']
    files=[f['file_id'] for f in store.list_files(sid) if f['name']=='synthetic_sales.csv']
    task=TaskSpec(session_id=sid,request='合成数据演示：计算amount合计并生成HTML报告，保留可追溯来源。未调用模型。',
        file_ids=files,expected_outputs=['html'])
    with store.lock:
        store.create_task(task,kind='demo_seed')
        store.update_task(task.task_id,status='running',started_at=utcnow())
    event=lambda k,message='',**kw:store.add_event(task.task_id,k,message,**kw)
    runtime=TaskRuntime(task,store,event,lambda:False)
    runtime.workflow_budget=WorkflowBudget(1,1000,20)
    nodes=[PlanNode(node_id='compute',role='analyst',instruction='计算合成文件amount合计',acceptance='已登记指标与源文件哈希'),
        PlanNode(node_id='verify',role='verifier',instruction='校验登记证据',acceptance='确定性硬规则通过',depends_on=['compute']),
        PlanNode(node_id='publish',role='report_designer',instruction='发布合成示例报告',acceptance='HTML可追溯',depends_on=['verify'])]
    plan=PlanSpec(goal='Synthetic deterministic demonstration; zero model calls',nodes=nodes)
    delivered={}
    def runner(node,inputs,feedback):
        if node.role=='analyst':
            result=DataService(store).analyze(task,files[0],'aggregate',aggregations={'amount':'sum'})
            return NodeResult(analysis_ids=[result.analysis_id])
        ids=[aid for value in inputs.values() for aid in value.analysis_ids]
        hard=check_evidence(runtime,ids)
        if node.role=='verifier':return NodeResult(verification=hard)
        if not hard.passed: raise RuntimeError('Demo evidence validation failed')
        result=ReportService(store).generate(task,ids,title='合成销售分析示例',formats=['html'])
        if result.status!='completed': raise RuntimeError('Demo report publication failed')
        delivered.update(analysis_ids=ids,report_ids=result.report_ids)
        return NodeResult(analysis_ids=ids,report_ids=result.report_ids)
    WorkflowScheduler(runtime,plan,runner,kind='report').run()
    response='合成示例：amount 合计 450。报告、节点和来源均可查看；本示例没有模型调用。'
    store.update_task(task.task_id,status='succeeded',stage='completed',finished_at=utcnow(),
        result=dict(status='completed',final_response=response,**delivered),final_response=response)
    store.append_message(sid,'user',task.request,task_id=task.task_id)
    store.append_message(sid,'assistant',response,task_id=task.task_id)


if __name__=='__main__':main()
