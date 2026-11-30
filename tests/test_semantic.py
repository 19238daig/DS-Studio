import pytest
from src.semantic import catalog, compile_metric
from src.database.policy import validate_sql
from src.storage import StoreError


def test_all_metric_templates_are_readonly_and_versioned():
    for metric in catalog():
        compiled = compile_metric(metric['id'], '2017-01-01', '2018-01-01')
        assert compiled['metric']['version'] == '1.0.0'
        assert len(compiled['definition_sha256']) == 64
        validate_sql(compiled['sql'], set(metric['tables']), params_count=2)
        assert compiled['params'] == ['2017-01-01', '2018-01-01']


def test_payment_and_item_grains_do_not_multiply_each_other():
    assert 'order_items' not in compile_metric('delivered_payment_total')['sql']
    assert 'order_payments' not in compile_metric('delivered_item_gmv')['sql']
    assert 'customer_unique_id' in compile_metric('delivered_customer_count')['sql']


@pytest.mark.parametrize('start,end', [('2020-01-01','2019-01-01'),('yesterday',None),('2020-01-01','2020-01-01')])
def test_metric_dates_are_validated(start,end):
    with pytest.raises(StoreError):
        compile_metric('delivered_order_count', start, end)
