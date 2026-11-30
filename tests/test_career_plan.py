from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
import pytest

from scripts.eval_full import score
from src.acceptance_suite import business_cases
from src.api import create_app
from src.config import Settings
from src.source_router_model import route_model
from src.workflows.budget import WorkflowBudget
from test_auto_sources import completed
from test_semantic_governance import governance_app
from test_database_core import isolated_postgres


def test_wrong_metric_and_irrelevant_clarification_fail(tmp_path):
    task=SimpleNamespace(session_id='one')
    cases={c['id']:c for c in business_cases()}
    key='delivered_item_gmv'
    analysis=SimpleNamespace(metrics={key:99,'unrelated':12},db_refs=[{'source_id':'olist','query_id':'q','result_artifact_id':'csv'}],
                             metric_definitions={key:{'source_id':'olist','query_id':'q'}})
    store=Mock()
    csv=tmp_path/'result.csv'
    csv.write_text(key+'\n12\n',encoding='utf8')
    store.resolve_artifact.return_value=csv
    store.get_analysis.return_value=analysis
    result=dict(status='completed',analysis_ids=['a'],final_response='99 BRL')
    assert score(store,task,result,cases['sql-gmv-0'],12)
    analysis.metrics[key]=12
    assert score(store,task,result,cases['sql-gmv-0'],12)
    result['final_response']='已交付商品成交额为 12 BRL。'
    assert not score(store,task,result,cases['sql-gmv-0'],12)
    result['final_response']='已交付商品成交额为 12 美元。'
    assert score(store,task,result,cases['sql-gmv-0'],12)
    result['final_response']='已交付商品成交额为 12 BRL。'
    csv.write_text('unrelated\n12\n',encoding='utf8')
    assert score(store,task,result,cases['sql-gmv-0'],12)
    result.update(status='waiting_user', final_response='你喜欢什么颜色？')
    assert score(store,task,result,cases['clarify-1'],None)
    result['final_response']='请确认转化率的分子和分母。'
    assert not score(store,task,result,cases['clarify-1'],None)


def test_router_settles_shared_budget_before_experts(tmp_path,monkeypatch):
    settings=Settings(workspace=tmp_path,api_key='test-only')
    model=Mock(model_name='local-test')
    model.invoke.return_value=SimpleNamespace(content='{"candidate_id":"a"}', usage_metadata={'total_tokens':19})
    monkeypatch.setattr('src.llm.build_source_router',lambda s:model)
    budget=WorkflowBudget(1,10000,10)
    assert route_model(settings,'amount',[{'id':'a'}],Mock(),budget=budget)=='a'
    assert budget.snapshot()['accounted_tokens']==19
    from src.agent_support import BudgetExceeded
    with pytest.raises(BudgetExceeded):
        budget.reserve(1)


def test_policy_dates_scope_and_citation(tmp_path):
    app=create_app(Settings(workspace=tmp_path,api_key=''))
    with TestClient(app) as client:
        store=app.state.store
        def session():
            return '/api/v1/sessions/'+client.post('/api/v1/sessions',json={}).json()['session_id']
        one=session()
        def ask(url,day):
            task=client.post(url+'/messages',json={'source_mode':'auto','content':f'按{day}生效的售后制度，计算售后工单超时率'}).json()
            return completed(client,store,task['task_id'])
        batch=client.post(one+'/after-sales-example')
        assert batch.status_code==200,batch.text
        assert client.post(one+'/after-sales-example').json()==batch.json()
        first=ask(one,'2025-03-31')
        assert '50.00%' in first['final_response'],first
        second=ask(one,'2025-08-31')
        assert '33.33%' in second['final_response'] and '（1/3）' in second['final_response']
        url='/api/v1/tasks/'+second['task_id']+'/policy-clause'
        assert '24 小时' in client.get(url).text
        assert ask(one,'2027-01-01')['status']=='waiting_user'
        assert ask(session(),'2025-03-31')['status']=='waiting_user'
        record=store.get_task(second['task_id'])
        policy=record['spec']['constraints']['file_domain']['policy_id']
        store.resolve_file(policy,record['session_id']).write_text('旧版本',encoding='utf8')
        assert client.get(url).status_code==409


def test_regional_reconciliation_and_per_version_review(governance_app):
    app,password,_=governance_app
    with TestClient(app) as client,TestClient(app) as outsider:
        for c,name in ((client,'admin'),(outsider,'outsider')):
            assert c.post('/api/v1/auth/login',json={'username':name,'password':password}).is_success
        sid=client.post('/api/v1/sessions',json={}).json()['session_id']
        tid=client.post(f'/api/v1/sessions/{sid}/messages',json={'source_mode':'auto',
                    'content':'生成2017年Olist区域经营复盘报告'}).json()['task_id']
        result=completed(client,app.state.store,tid)
        assert result['status']=='succeeded',result
        rid=result['result']['report_ids'][0]
        html=client.get('/api/v1/artifacts/'+rid+'/download')
        body=BeautifulSoup(html.content,'html.parser')
        assert '待核对' in body.get_text() or '另行对账' in body.get_text()
        analyses=[app.state.store.get_analysis(a,sid) for a in result['result']['analysis_ids']]
        metrics=next(a.metrics for a in analyses if 'unreconciled_balance' in a.metrics)
        assert Decimal(metrics['payment_goods_difference'])==3 and Decimal(metrics['unreconciled_balance'])==0
        endpoint='/api/v1/tasks/'+tid+'/review'
        assert client.post(endpoint,json={'artifact_id':'wrong','decision':'accepted'}).status_code==422
        assert client.post(endpoint,json={'artifact_id':rid,'decision':'revise','reason':'请调整标题'}).is_success
        trial={'artifact_id':rid,'decision':'accepted','manual_minutes':12,'assisted_minutes':4}
        assert client.post(endpoint,json=trial).is_success
        assert client.post(endpoint,json=trial).json()['review']['revisions']==1
        stats=client.get('/api/v1/engineering/task-reviews').json()
        assert (stats['reviewed'],stats['initially_accepted'],stats['accepted'])==(1,0,1)
        assert outsider.get(endpoint).status_code in {403,404}
        assert outsider.get('/api/v1/engineering/task-reviews').json()['reviewed']==0
