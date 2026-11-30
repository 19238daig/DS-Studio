from decimal import Decimal
from uuid import uuid4
import psycopg
from psycopg import sql
import pytest
from pydantic import ValidationError
from src.semantic_query import SemanticQuery, compile_query
from src.database.policy import validate_sql
from test_database_core import isolated_postgres


@pytest.mark.parametrize('change', [dict(metric_ids=['made_up']), dict(dimensions=['raw_sql']),
    dict(order_by='amount;DROP TABLE x'), dict(customer_states=["SP' OR TRUE"]),
    dict(start_date='2018-01-01', end_date='2017-01-01'), dict(limit=1001)])
def test_semantic_input_cannot_inject_sql_or_invalid_scope(change):
    with pytest.raises(ValidationError):
        SemanticQuery.model_validate({'metric_ids': ['delivered_order_count'], **change})


def test_compiled_query_is_readonly_and_enforces_all_filters():
    q = SemanticQuery(metric_ids=['delivered_item_gmv', 'delivered_payment_total', 'delivered_item_aov'],
        dimensions=['customer_state', 'purchase_month'], customer_states=['SP'],
        start_date='2017-01-01', end_date='2018-01-01', order_by='delivered_item_gmv', limit=5)
    compiled = compile_query(q)
    checked = validate_sql(compiled['sql'], set(compiled['tables']), params_count=len(compiled['params']))
    assert set(checked['tables']) == set(compiled['tables'])
    assert compiled['params'] == ['2017-01-01', '2018-01-01', 'SP', 5]


def test_real_sql_preaggregation_prevents_payment_item_fanout(isolated_postgres):
    name = 'semantic_' + uuid4().hex
    config = dict(isolated_postgres)
    with psycopg.connect(**config) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    try:
        with psycopg.connect(**{**config, 'dbname': name}) as conn:
            conn.execute('CREATE SCHEMA olist')
            conn.execute('CREATE TABLE olist.orders(order_id text,customer_id text,order_status text,order_purchase_timestamp timestamp)')
            conn.execute('CREATE TABLE olist.order_items(order_id text,price numeric,freight_value numeric)')
            conn.execute('CREATE TABLE olist.order_payments(order_id text,payment_value numeric)')
            conn.execute('CREATE TABLE olist.customers(customer_id text,customer_unique_id text,customer_state text)')
            conn.execute("INSERT INTO olist.orders VALUES ('o1','c1','delivered','2017-01-01'),('o2','c2','delivered','2018-01-01')")
            conn.execute("INSERT INTO olist.customers VALUES ('c1','u1','SP'),('c2','u2','RJ')")
            conn.execute("INSERT INTO olist.order_items VALUES ('o1',10,1),('o1',20,2),('o2',999,0)")
            conn.execute("INSERT INTO olist.order_payments VALUES ('o1',12),('o1',18),('o2',999)")
            compiled = compile_query(SemanticQuery(metric_ids=['delivered_order_count', 'delivered_item_gmv',
                'delivered_payment_total', 'delivered_item_aov'], dimensions=['customer_state'],
                customer_states=['SP'], start_date='2017-01-01', end_date='2018-01-01'))
            with psycopg.RawCursor(conn) as cursor:
                cursor.execute(compiled['sql'], compiled['params'])
                assert cursor.fetchall() == [('SP', 1, Decimal(30), Decimal(30), Decimal(30))]
            conn.execute("INSERT INTO olist.orders VALUES ('orphan','missing','delivered','2017-02-01')")
            counts = compile_query(SemanticQuery(metric_ids=['delivered_order_count', 'delivered_customer_count']))
            with psycopg.RawCursor(conn) as cursor:
                cursor.execute(counts['sql'], counts['params'])
                assert cursor.fetchall() == [(3, 2)]  # optional dimensions cannot drop an order
    finally:
        with psycopg.connect(**config) as admin:
            admin.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))
