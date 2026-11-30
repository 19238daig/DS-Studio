"""Integration of the approved release gate, provenance and report delivery."""
from decimal import Decimal
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.types.json import Jsonb
import pytest

from src.api import create_app
from src.config import Settings
from src.database import DatabaseService
from src.jobs import execute_task
from src.platform_db import MIGRATION, password_hash, workspace_context
from src.schemas import TaskSpec
from src.storage import StoreError
from test_database_core import isolated_postgres


@pytest.fixture
def governance_app(tmp_path, isolated_postgres):
    name = 'semantic_' + uuid4().hex
    config = dict(isolated_postgres)
    password = 'isolated-semantic-check-password'
    with psycopg.connect(**config) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    try:
        with psycopg.connect(**{**config, 'dbname': name}) as admin:
            admin.execute(MIGRATION)
            admin.execute('CREATE SCHEMA olist AUTHORIZATION ds_test_owner')
            admin.execute('SET ROLE ds_test_owner')
            admin.execute('''
                CREATE TABLE olist.customers(customer_id text PRIMARY KEY, customer_unique_id text, customer_state text);
                CREATE TABLE olist.orders(order_id text PRIMARY KEY, customer_id text, order_status text, order_purchase_timestamp timestamp);
                CREATE TABLE olist.order_items(order_id text, order_item_id integer, price numeric, freight_value numeric,
                    PRIMARY KEY(order_id, order_item_id));
                CREATE TABLE olist.order_payments(order_id text, payment_sequential integer, payment_value numeric,
                    PRIMARY KEY(order_id, payment_sequential));
                INSERT INTO olist.customers VALUES ('c1','u1','SP'),('c2','u1','RJ'),('c3','u2','MG');
                INSERT INTO olist.orders VALUES ('o1','c1','delivered','2017-01-01'),
                    ('o2','c2','delivered','2017-02-03'),('o3','c3','delivered','2017-07-01'),
                    ('o4','c1','delivered','2018-01-01');
                INSERT INTO olist.order_items VALUES ('o1',1,30,1),('o1',2,20,2),('o2',1,20,1),('o3',1,10,0);
                INSERT INTO olist.order_payments VALUES ('o1',1,23),('o1',2,30),('o2',1,21),('o3',1,10);
                GRANT USAGE ON SCHEMA olist TO ds_test_reader;
                GRANT SELECT ON ALL TABLES IN SCHEMA olist TO ds_test_reader;
                RESET ROLE;
            ''')
            admin.execute("INSERT INTO ds_platform.workspaces(id,name,sources) VALUES ('pilot','Pilot',%s),('other','Other',%s)",
                          (Jsonb(['olist']), Jsonb([])))
            hashed = password_hash(password)
            for uid in ['admin', 'author', 'business', 'steward', 'outsider']:
                admin.execute('INSERT INTO ds_platform.users(id,username,password_hash,platform_admin) VALUES (%s,%s,%s,%s)',
                              (uid, uid, hashed, uid == 'admin'))
                admin.execute('INSERT INTO ds_platform.memberships VALUES (%s,%s,%s)',
                              ('other' if uid == 'outsider' else 'pilot', uid, 'owner' if uid == 'admin' else 'analyst'))
        settings = Settings(workspace=tmp_path, platform_enabled=True, db_enabled=True, db_host=config['host'],
            db_port=config['port'], db_name=name, db_user='ds_test_reader', db_password='unused-for-trust-fixture',
            platform_db_user=config['user'], platform_db_password='unused-for-trust-fixture')
        yield create_app(settings), password, {**config, 'dbname': name}
    finally:
        assert name.startswith('semantic_') and len(name) == 41
        with psycopg.connect(**config) as admin:
            admin.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))


def test_publish_pin_deny_and_deliver(governance_app):
    app, password, pg = governance_app
    store = app.state.store
    path = '/api/v1/engineering/semantic/releases'

    def signed_in(uid):
        client = TestClient(app)
        assert client.post('/api/v1/auth/login', json={'username': uid, 'password': password}).status_code == 200
        return client

    with signed_in('admin') as admin, signed_in('author') as author, signed_in('business') as business, \
         signed_in('steward') as steward, signed_in('outsider') as outsider:
        (store.root / 'KB' / 'terms.md').write_text('商品成交额不含运费。', encoding='utf8')
        rule = store.refresh_kb()[0]
        session = admin.post('/api/v1/sessions', json={'title': 'Semantic release'}).json()['session_id']
        session_url = '/api/v1/sessions/' + session
        for uid, role in [('author', 'data_steward'), ('business', 'business_owner'), ('steward', 'data_steward')]:
            assert admin.post(path, json={'action': 'assign', 'user_id': uid, 'review_role': role}).status_code == 200

        def change(client, action, release='test-v1', status=200, **fields):
            response = client.post(path, json={'action': action, 'release_id': release, **fields})
            assert response.status_code == status, response.text
            return response.json()

        change(author, 'draft', session_id=session, document_references=[
            {'metric_id': 'delivered_item_gmv', 'file_id': rule['file_id'], 'location': 'paragraph 1'}])
        change(author, 'approve', status=403)
        change(business, 'approve')
        change(admin, 'activate', status=409)
        change(steward, 'approve')
        assert change(admin, 'activate')['active'] == 'test-v1'
        automatic = author.post(session_url + '/messages',
            json={'content': 'Olist 已交付订单数是多少？', 'source_mode': 'auto'})
        assert automatic.status_code == 202
        automatic_id = automatic.json()['task_id']
        store.update_task(automatic_id, status='running')
        execute_task(automatic_id, store.settings)
        selected = author.get('/api/v1/tasks/' + automatic_id).json()
        assert selected['status'] == 'succeeded', selected.get('error')
        assert selected['source_resolution']['release_id'] == 'test-v1'
        assert selected['telemetry']['total_tokens'] == 0
        graph_url = '/api/v1/engineering/semantic/graph'
        assert outsider.get(graph_url).status_code == 403
        graph = admin.get(graph_url, params={'depth': 2, 'focus': 'metric:delivered_item_gmv'}).json()
        assert any(edge['relation'] == 'definition_source' for edge in graph['edges'])
        assert outsider.get('/api/v1/engineering/metrics').json()['items'] == []
        query = {'metric_ids': ['delivered_item_gmv', 'delivered_payment_total', 'delivered_customer_count'],
            'dimensions': ['customer_state'], 'start_date': '2017-01-01', 'end_date': '2018-01-01',
            'order_by': 'delivered_item_gmv', 'limit': 3}
        response = author.post(session_url + '/semantic/query', json={'query': query, 'html_report': True})
        assert response.status_code == 202, response.text
        tid = response.json()['task_id']
        task_url = '/api/v1/tasks/' + tid
        assert outsider.get(task_url + '/semantic-evidence').status_code == 404
        task = TaskSpec.model_validate(store.get_task(tid)['spec'])
        assert task.constraints['semantic_release']['id'] == 'test-v1'
        token = workspace_context.set({'id': 'pilot', 'sources': ['olist']})
        try:
            db = DatabaseService(store)
            with pytest.raises(StoreError, match='认证数据源'):
                db.query_batch(task, 'olist', [{'sql': 'SELECT 1', 'purpose': 'preview'}])
            with pytest.raises(StoreError) as error:
                db.preview(task, 'olist', 'orders')
            assert error.value.code == 'semantic_preview_disabled'
        finally:
            workspace_context.reset(token)
        store.update_task(tid, status='running')
        execute_task(tid, store.settings)
        completed = admin.get(task_url).json()
        assert completed['status'] == 'succeeded', completed['error']
        assert completed['telemetry']['total_tokens'] == 0
        evidence = admin.get(task_url + '/semantic-evidence')
        assert evidence.status_code == 200, evidence.text
        values = evidence.json()['items']
        assert values and all(p['certified'] and p['release_id'] == 'test-v1' for p in values)
        report = completed['result']['report_ids'][0]
        report_url = '/api/v1/artifacts/' + report
        html = admin.get(report_url + '/preview')
        assert html.status_code == 200, html.text
        assert '<svg' in html.text and '结论' in html.text and '<table' not in html.text
        assert '同期已交付订单支付额' in html.text
        impact = admin.get(session_url + '/semantic/impact', params={'metric_id': 'delivered_item_gmv'}).json()
        assert impact['items'][0]['artifact_id'] == report
        assert impact['projected'] == 1 and impact['edges']
        assert report in str(admin.get(session_url).json()['report_versions'])
        query_id = values[0]['query_id']
        query_ref = store._index('database_queries')[query_id]
        with psycopg.connect(**pg) as conn:
            expected = conn.execute('SELECT sum(price) FROM olist.order_items WHERE order_id=%s', ('o1',)).fetchone()[0]
        result = admin.get('/api/v1/artifacts/' + query_ref['result_artifact_id'] + '/download')
        assert result.status_code == 200 and f'SP,{expected},53,1' in result.text
        assert Decimal(expected) == 50
        assert author.get('/api/v1/artifacts/' + query_ref['sql_artifact_id'] + '/download').status_code == 403
        future = author.post(session_url + '/messages', json={
            'content': '2026年已交付订单数是多少？', 'database_source_ids': ['olist']}).json()['task_id']
        store.update_task(future, status='running')
        execute_task(future, store.settings)
        assert admin.get('/api/v1/tasks/' + future).json()['status'] == 'waiting_user'
        next_query = author.post(session_url + '/semantic/query', json={'query': query}).json()['task_id']
        change(author, 'draft', 'test-v2')
        change(business, 'approve', 'test-v2')
        change(steward, 'approve', 'test-v2')
        change(admin, 'activate', 'test-v2')
        assert change(admin, 'activate', 'test-v1')['active'] == 'test-v1'
        change(admin, 'revoke')
        assert admin.get(task_url + '/semantic-evidence').json()['items'][0]['revoked']
        assert admin.get(report_url + '/preview').content == html.content
        store.update_task(next_query, status='running')
        execute_task(next_query, store.settings)
        assert admin.get('/api/v1/tasks/' + next_query).json()['status'] == 'failed'
        assert author.post(session_url + '/semantic/query', json={'query': query}).status_code == 409
        with psycopg.connect(**pg) as conn:
            conn.execute("UPDATE ds_platform.workspaces SET sources='[]' WHERE id='pilot'")
        assert admin.get(report_url + '/download').status_code == 403
        assert admin.get(task_url).status_code == 403
        history = admin.get(session_url).json()
        assert report not in str(history['report_versions'])
        assert any('当前授权范围' in msg['content'] for msg in history['messages'])
