import hashlib

import pytest
from fastapi.testclient import TestClient

from src.api import create_app
from src.backends import KnowledgeService
from src.config import Settings
from src.jobs import execute_task
from src.schemas import TaskSpec
from src.source_router_model import validate_decision
from src.source_selection import resolve_sources, verify_bound
from src.storage import StoreError
from test_semantic_governance import governance_app
from test_database_core import isolated_postgres


def completed(client, store, task_id):
    store.update_task(task_id, status='running')
    execute_task(task_id, store.settings)
    return client.get('/api/v1/tasks/' + task_id).json()


def test_file_autoselect_respects_mode_and_file_snapshot(tmp_path):
    app = create_app(Settings(workspace=tmp_path))
    store = app.state.store
    (tmp_path / 'KB' / 'winequality-white.csv').write_text('pH;quality\n3.1;6\n3.5;6\n', encoding='utf-8')
    (tmp_path / 'KB' / 'winequality-red.csv').write_text('pH;quality\n3.6;6\n', encoding='utf-8')
    with TestClient(app) as client:
        sid = client.post('/api/v1/sessions', json={}).json()['session_id']
        messages = f'/api/v1/sessions/{sid}/messages'
        question = '白葡萄酒的平均 pH 值是多少？'
        task_id = client.post(messages, json={'source_mode': 'auto', 'content': question}).json()['task_id']
        task = completed(client, store, task_id)
        assert task['status'] == 'succeeded', task.get('error')
        assert task['final_response'] == '白葡萄酒的平均 pH 值为 3.300。'
        assert task['telemetry']['total_tokens'] == 0
        assert [item['name'] for item in task['source_resolution']['sources']] == ['winequality-white.csv']
        assert 'bound_sources' not in task['spec']['constraints']
        pending = client.post(messages, json={'source_mode': 'manual', 'file_ids': [], 'content': question}).json()
        manual = completed(client, store, pending['task_id'])
        assert manual['status'] == 'waiting_user' and manual['spec']['file_ids'] == []
        pending = client.post(messages, json={'source_mode': 'none', 'content': question}).json()
        none = completed(client, store, pending['task_id'])
        assert none['status'] == 'waiting_user' and none['source_resolution']['sources'] == []
        assert client.post(messages, json={'source_mode': 'none', 'file_ids': task['spec']['file_ids'],
                                           'content': question}).status_code == 422
        stored = TaskSpec.model_validate(store.get_task(task_id)['spec'])
        (tmp_path / 'KB' / 'winequality-white.csv').write_text('pH\n4.0\n', encoding='utf-8')
        with pytest.raises(StoreError):
            verify_bound(store, stored, files=True)


def test_source_selection_resolves_only_scoped_database_and_preserves_report(governance_app):
    app, password, _ = governance_app
    store = app.state.store
    with TestClient(app) as client, TestClient(app) as outsider:
        assert client.post('/api/v1/auth/login', json={'username': 'admin', 'password': password}).is_success
        assert outsider.post('/api/v1/auth/login', json={'username': 'outsider', 'password': password}).is_success
        sid = client.post('/api/v1/sessions', json={}).json()['session_id']
        messages = f'/api/v1/sessions/{sid}/messages'
        outsider_session = outsider.post('/api/v1/sessions', json={}).json()['session_id']
        outside_id = outsider.post(f'/api/v1/sessions/{outsider_session}/messages',
            json={'content': 'Olist 已交付订单数是多少？', 'source_mode': 'auto'}).json()['task_id']
        denied = completed(outsider, store, outside_id)
        assert denied['status'] == 'waiting_user'
        assert denied['source_resolution']['sources'] == []
        task_id = client.post(messages, json={'content': 'Olist 已交付订单数是多少？', 'source_mode': 'auto'}).json()['task_id']
        task = completed(client, store, task_id)
        assert task['status'] == 'succeeded', task.get('error')
        assert '4 单' in task['final_response'] and task['telemetry']['total_tokens'] == 0
        assert task['spec']['database_tables'] == {'olist': ['olist.orders']}
        task_id = client.post(messages, json={'content': '销售额是多少？', 'source_mode': 'auto'}).json()['task_id']
        task = completed(client, store, task_id)
        assert task['status'] == 'waiting_user'
        choice = task['source_resolution']['choices'][0]
        chosen = client.post(messages, json={'content': choice['label'], 'source_mode': 'auto',
            'reply_to_task_id': task_id, 'source_choice_id': choice['id']})
        assert chosen.is_success, chosen.text
        answer = completed(client, store, chosen.json()['task_id'])
        assert answer['status'] == 'succeeded' and '80.00 BRL' in answer['final_response'], answer.get('error')
        task_id = client.post(messages, json={'content': '生成2017年Olist各客户州商品成交额Top3报告',
            'source_mode': 'auto'}).json()['task_id']
        report = completed(client, store, task_id)
        assert report['status'] == 'succeeded', report.get('error')
        rid = report['result']['report_ids'][0]
        original = client.get('/api/v1/artifacts/' + rid + '/download')
        assert original.is_success
        previous = hashlib.sha256(original.content).hexdigest()
        revision_id = client.post(messages, json={'content': '把上一份Top3报告改成Top2',
            'source_mode': 'auto'}).json()['task_id']
        revision = completed(client, store, revision_id)
        assert revision['status'] == 'succeeded', revision.get('error')
        assert revision['result']['report_ids'][0] != rid
        assert revision['telemetry']['total_tokens'] == 0
        assert hashlib.sha256(client.get('/api/v1/artifacts/' + rid + '/download').content).hexdigest() == previous
        assert not [item for item in store.list_artifacts(revision_id) if item.kind == 'sql']


@pytest.mark.parametrize('content', ['{"candidate_id":"hidden"}', '{"candidate_id":"a","sql":"anything"}',
                                     'prose', '{"candidate_id":null}'])
def test_router_rejects_unlisted_ids_and_extra_actions(content):
    assert validate_decision(content, [{'id': 'a'}]) is None


def test_similar_catalog_candidates_ask_and_named_document_stays_scoped(tmp_path, monkeypatch):
    app = create_app(Settings(workspace=tmp_path))
    store = app.state.store
    for name, text in {'仓库盘点.md': '代理盘点政策内容。',
                       'warehouse.csv': 'inventory\n1\n', 'archive.csv': 'inventory\n2\n'}.items():
        (tmp_path / 'KB' / name).write_text(text, encoding='utf-8')

    def unexpected(*args):
        raise AssertionError('A close ranking should ask before invoking a model')

    monkeypatch.setattr('src.source_router_model.route_model', unexpected)
    with TestClient(app) as client:
        sid = client.post('/api/v1/sessions', json={}).json()['session_id']
        for item in store.list_files(sid):
            if item['name'].endswith('.csv'):
                store.update_file_metadata(item['file_id'], sid, profiles=[{'columns': ['inventory']}])
        messages = f'/api/v1/sessions/{sid}/messages'
        candidate = client.post(messages, json={'content': '统计 inventory 数据', 'source_mode': 'auto'}).json()
        result = completed(client, store, candidate['task_id'])
        assert result['status'] == 'waiting_user' and result['source_resolution']['reason'] == 'ambiguous_candidates'
        assert len(result['source_resolution']['choices']) == 2
        assert not result['spec']['file_ids'] and result['telemetry']['model_calls'] == 0
        named = client.post(messages, json={'content': '查看仓库盘点.md中的规则', 'source_mode': 'auto'}).json()
        result = completed(client, store, named['task_id'])
        assert result['source_resolution']['sources'][0]['kind'] == 'document'
        bound = KnowledgeService(store, result['spec']['file_ids']).snippets(sid)
        assert bound and all(chunk['name'] == '仓库盘点.md' for chunk in bound)


def test_question_selects_session_or_kb_by_topic_with_no_picker(tmp_path):
    app = create_app(Settings(workspace=tmp_path,api_key='',db_enabled=False))
    store = app.state.store
    with TestClient(app) as client:
        sid=client.post('/api/v1/sessions',json={}).json()['session_id']
        def add(name,source):
            path=tmp_path / ('KB' if source=='kb' else 'input/'+sid) / name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text('amount\n7\n',encoding='utf8')
            return store.register_file(path,name,None if source=='kb' else sid,source=source)['file_id']
        hr=add('emp.csv','kb')
        mexico=add('墨西哥项目数据.csv','kb')
        draft=add('local.csv','upload')
        def resolve(question):
            submitted=client.post(f'/api/v1/sessions/{sid}/messages',json={'content':question,'source_mode':'auto'})
            spec=TaskSpec.model_validate(store.get_task(submitted.json()['task_id'])['spec'])
            result,clarify=resolve_sources(spec,store,lambda *a,**kw:None,lambda:False)
            assert clarify is None,clarify
            return result.file_ids
        assert resolve('查询员工数量')==[hr]
        assert resolve('帮我生成墨西哥项目经营报告')==[mexico]
        assert resolve('分析刚上传的文件')==[draft]
        assert resolve('生成一份分析报告')==[draft]
        eu=add('EU value1.csv','kb')
        assert resolve('分析 EU value1.csv 中的数据')==[eu]


def test_open_database_question_discovers_authorized_catalog(governance_app):
    from src.platform_db import workspace_context
    app,password,_=governance_app
    store=app.state.store
    with TestClient(app) as client:
        client.post('/api/v1/auth/login',json={'username':'admin','password':password}).raise_for_status()
        sid=client.post('/api/v1/sessions',json={}).json()['session_id']
        tid=client.post(f'/api/v1/sessions/{sid}/messages',json={'content':'生成 freight_value 分布报告',
            'source_mode':'auto'}).json()['task_id']
        scope=workspace_context.set(client.get('/api/v1/auth/me').json()['workspace'])
        try:
            spec=TaskSpec.model_validate(store.get_task(tid)['spec'])
            selected,question=resolve_sources(spec,store,lambda *a,**kw:None,lambda:False)
            assert not question
            assert selected.database_source_ids==['olist']
            assert 'olist.order_items' in selected.database_tables['olist']
            assert store.get_task(tid)['source_resolution']['reason']=='catalog_match'
        finally:
            workspace_context.reset(scope)
