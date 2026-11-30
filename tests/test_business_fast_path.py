"""Questions with extra business constraints must never lose those constraints."""
import pytest
from src.schemas import TaskSpec
from src.semantic import match_metric_question
from src.telemetry import summarize_task


def question(text, **changes):
    return TaskSpec(session_id='test', request=text, database_source_ids=['olist'], **changes)


@pytest.mark.parametrize('text,metric,start,end', [
    ('Olist 已交付订单数是多少？只给最终结论。','delivered_order_count',None,None),
    ('Olist 已交付订单独立客户数是多少？使用 customer_unique_id 去重，只给最终结论。','delivered_customer_count',None,None),
    ('请查询2017年已交付商品成交额是多少？','delivered_item_gmv','2017-01-01','2018-01-01'),
    ('2018年12月已交付订单支付总额是多少？','delivered_payment_total','2018-12-01','2019-01-01'),
    ('已交付订单运费总额是多少？','delivered_freight_total',None,None),
    ('已交付商品客单价是多少？','delivered_item_aov',None,None),
])
def test_exact_catalog_question(text,metric,start,end):
    assert match_metric_question(question(text)) == dict(source_id='olist',metric_id=metric,start_date=start,end_date=end)


@pytest.mark.parametrize('text', [
    '已交付订单数和取消订单数是多少？', '2017年已交付订单数同比增长多少？',
    '已交付订单数是多少？只看 SP 州', '已交付商品成交额按州排名 Top5',
    '已交付订单数只计算有好评的订单', '已交付订单数，不要包括2017年',
    '已交付订单数是多少？生成HTML报告', '已交付订单数是多少？但不统计重复客户',
    '已交付订单数是多少？使用customer_unique_id去重', 'GMV是多少？',
    '2017年13月已交付订单数是多少？', '最近一个月已交付订单数是多少？',
    '把报告中的已交付订单数删掉', '2017年至2018年已交付订单数是多少？',
    '白葡萄酒平均pH是多少',
])
def test_constraints_and_unclear_requests_fall_through(text):
    assert match_metric_question(question(text)) is None


@pytest.mark.parametrize('changes', [
    {'file_ids':['file']}, {'analysis_ids':['analysis']}, {'expected_outputs':['html']},
    {'database_tables':{'olist':['olist.sellers']}}, {'database_tables':{'olist':[]}},
    {'constraints':{'report_revision':{'base_report_id':'report'}}},
])
def test_explicit_selection_and_revision_are_authoritative(changes):
    assert match_metric_question(question('已交付订单数是多少',**changes)) is None
    task = question('已交付订单数是多少')
    assert match_metric_question(task.model_copy(update={'database_source_ids':['sellers_restricted']})) is None


def test_no_model_accounting_requires_verified_execution_and_terminal_success():
    task={'status':'succeeded','result':{'execution_mode':'catalog_metric'}}
    summary=summarize_task(task,[])
    assert summary['total_tokens'] == 0 and summary['usage_status'] == 'not_required'
    assert summary['cost_usd'] == 0 and summary['model_calls'] == 0
    assert summarize_task({**task,'status':'failed'},[])['total_tokens'] is None
    assert summarize_task({'status':'succeeded'},[])['total_tokens'] is None
    assert summarize_task(task,[{'type':'model_started','call_id':'actual'}])['total_tokens'] is None
