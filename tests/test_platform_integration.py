"""Opt-in isolated PostgreSQL integration: DS_TEST_POSTGRES=1 pytest this file.

Creates and removes only a randomly named ds_upgrade_test_* database.
"""
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
import pytest
import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from fastapi.testclient import TestClient
from src.config import get_settings
from src.platform_db import MIGRATION, PlatformDB, password_hash
from src.storage import Store
from src.services import Services
from src.schemas import MessageRequest

pytestmark = pytest.mark.skipif(os.environ.get('DS_TEST_POSTGRES') != '1', reason='Opt-in isolated PostgreSQL test')


@pytest.fixture
def platform_settings(tmp_path):
    original = get_settings()
    name = 'ds_upgrade_test_' + secrets.token_hex(6)
    kwargs = dict(host=original.db_host,port=original.db_port,user=original.db_admin_user,
                  password=original.db_admin_password.get_secret_value())
    with psycopg.connect(dbname=original.db_name, autocommit=True, **kwargs) as conn:
        conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    settings = original.model_copy(update=dict(workspace=tmp_path, platform_enabled=True,
        platform_db_name=name,platform_db_user=original.db_admin_user,
        platform_db_password=original.db_admin_password,db_enabled=True,embedding_backend='local'))
    try:
        db = PlatformDB(settings)
        with db.connection() as conn:
            conn.execute(MIGRATION)
            for user,wid,role in [('alice','a','owner'),('bob','b','viewer')]:
                conn.execute('INSERT INTO ds_platform.users(id,username,password_hash) VALUES (%s,%s,%s)',(user,user,password_hash('test-password-1234')))
                conn.execute('INSERT INTO ds_platform.workspaces VALUES (%s,%s,%s)',(wid,wid,Jsonb([])))
                conn.execute('INSERT INTO ds_platform.memberships VALUES (%s,%s,%s)',(wid,user,role))
        yield settings
    finally:
        # Exact generated database only; existing agent_conn is never dropped.
        assert name.startswith('ds_upgrade_test_') and len(name)==28
        with psycopg.connect(dbname=original.db_name,autocommit=True,**kwargs) as conn:
            conn.execute(sql.SQL('DROP DATABASE {} WITH (FORCE)').format(sql.Identifier(name)))


def test_auth_workspace_role_and_resource_boundaries(platform_settings):
    from src.api import create_app
    app = create_app(platform_settings)
    with TestClient(app) as alice, TestClient(app) as bob:
        assert alice.get('/api/v1/sessions').status_code == 401
        assert alice.post('/api/v1/auth/login',json=dict(username='alice',password='bad')).status_code==401
        assert alice.post('/api/v1/auth/login',json=dict(username='alice',password='test-password-1234')).status_code==200
        assert bob.post('/api/v1/auth/login',json=dict(username='bob',password='test-password-1234')).status_code==200
        own=alice.post('/api/v1/sessions',json={'title':'Private'}).json()
        assert own['workspace_id']=='a'
        assert bob.get('/api/v1/sessions').json()['items']==[]
        assert bob.get('/api/v1/sessions/'+own['session_id']).status_code==404
        assert bob.post('/api/v1/sessions',json={'title':'forbidden'}).status_code==403
        assert alice.get('/api/v1/database/sources/olist/catalog').status_code==403
        task=alice.post('/api/v1/sessions/'+own['session_id']+'/messages',json={'content':'hello'}).json()
        assert bob.get('/api/v1/tasks/'+task['task_id']).status_code==404
        assert alice.post('/api/v1/auth/workspace',json={'workspace_id':'b'}).status_code==404
        assert alice.post('/api/v1/auth/logout').status_code==204
        assert alice.get('/api/v1/sessions').status_code==401


def test_atomic_idempotency_and_rollback_across_stores(platform_settings):
    store=Store(platform_settings)
    sid=store.new_session()['session_id']
    def submit(_):
        return Services(Store(platform_settings)).submit(sid,MessageRequest(content='same question'),key='same-key')['task_id']
    with ThreadPoolExecutor(max_workers=4) as executor:
        ids=list(executor.map(submit,range(8)))
    assert len(set(ids))==1
    assert len(store.get_session(sid)['messages'])==1
    with pytest.raises(RuntimeError):
        with store.lock:
            new=store.new_session()
            raise RuntimeError('rollback')
    assert store.read_json('state/sessions/'+new['session_id']+'.json') is None
    assert not (platform_settings.root/'state/tasks'/f'{ids[0]}.json').exists()
