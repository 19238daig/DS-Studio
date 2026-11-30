from src.agents import analyst_tools
from test_workflow_execution import runtime


def test_schema_search_only_ranks_selected_tables(runtime,monkeypatch):
    runtime.task.database_source_ids=['olist']
    runtime.task.database_tables={'olist':['olist.orders']}
    monkeypatch.setattr(runtime.database,'catalog',lambda _:dict(source_id='olist',tables=[
        dict(name='orders',qualified_name='olist.orders',description='订单',columns=[{'name':'order_status'}]),
        dict(name='customers',qualified_name='olist.customers',description='客户',columns=[{'name':'customer_state'}])]))
    tool=next(t for t in analyst_tools(runtime) if t.name=='search_database_schema')
    result=tool.invoke(dict(source_id='olist',query='订单 order_status'))
    assert [t['name'] for t in result['tables']]==['orders']
    assert tool.invoke(dict(source_id='olist',query='customer_state'))['tables']==[]
    denied=tool.invoke(dict(source_id='sellers_restricted',query='orders'))
    assert denied['status']=='error' and denied['code']=='database_source_not_selected'
