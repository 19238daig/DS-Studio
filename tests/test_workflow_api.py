import pytest
from fastapi.testclient import TestClient
from src.api import create_app
from src.config import Settings
from src.schemas import TaskSpec
from src.storage import StoreError


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(workspace=tmp_path, _env_file=None))
    with TestClient(app) as c:
        yield c


def test_empty_workflow_is_explicit_and_read_only(client):
    sid = client.post('/api/v1/sessions', json={'title': 'workflow'}).json()['session_id']
    store = client.app.state.store
    record = store.create_task(TaskSpec(session_id=sid, request='x'))
    tid = record['task_id']
    assert client.get(f'/api/v1/tasks/{tid}/workflow').json() is None
    assert client.get(f'/api/v1/tasks/{tid}/evidence').json() == {'items': []}
    assert client.get(f'/api/v1/tasks/{tid}/nodes/missing').status_code == 404
    assert store.get_task(tid)['status'] == 'queued'
    assert len(store.list_tasks()) == 1


def test_workflow_reads_respect_session_authorization(client, monkeypatch):
    store = client.app.state.store
    sid = store.new_session()['session_id']
    tid = store.create_task(TaskSpec(session_id=sid, request='x'))['task_id']
    def deny(_):
        raise StoreError('Not found', 404, 'not_found')
    monkeypatch.setattr(store, 'get_session', deny)
    for suffix in ('workflow', 'evidence', 'nodes/a'):
        assert client.get(f'/api/v1/tasks/{tid}/{suffix}').status_code == 404


def test_openapi_contains_typed_workflow_and_all_specialists(client):
    schema = client.get('/openapi.json').json()
    assert 'workflow' in schema['components']['schemas']['TaskResponse']['properties']
    roles = schema['components']['schemas']['PlanNode']['properties']['role']['enum']
    assert set(roles) == {'retriever', 'sql_analyst', 'analyst', 'verifier', 'report_designer'}
