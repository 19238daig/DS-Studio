from src.config import Settings
from src.jobs import execute_task
from src.schemas import MessageRequest, TaskSpec
from src.semantic_files import wine_scalar_binding
from src.semantic_graph import task_semantic_evidence
from src.services import Services
from src.storage import Store


def test_file_binding_keeps_wine_samples_and_olist_separate(tmp_path):
    store = Store(Settings(workspace=tmp_path))
    (store.root / 'KB' / 'winequality-white.csv').write_text('pH;quality\n3.1;6\n3.5;5\n;5\n', encoding='utf8')
    fid = store.refresh_kb()[0]['file_id']
    sid = store.new_session('Wine')['session_id']
    spec = Services(store).submit(sid, MessageRequest(
        content='白葡萄酒的平均PH值', file_ids=[fid]))['spec']
    task = TaskSpec.model_validate(spec)
    assert wine_scalar_binding(task.model_copy(update={'request': '红葡萄酒的平均PH值'}), store) is None
    assert wine_scalar_binding(task.model_copy(update={'request': '白葡萄酒平均PH值，只看优质'}), store) is None
    store.update_task(task.task_id, status='running')
    execute_task(task.task_id, store.settings)
    result = store.get_task(task.task_id)
    assert result['status'] == 'succeeded', result['error']
    assert result['final_response'] == '白葡萄酒的平均 pH 值为 3.300。'
    evidence = task_semantic_evidence(store, task.task_id)['items']
    assert evidence[0]['release_id'] == 'wine-v1' and evidence[0]['source_file']['name'] == 'winequality-white.csv'
