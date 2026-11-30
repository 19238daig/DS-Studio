from src.config import Settings
from src.storage import Store
from src.schemas import TaskSpec
from src.data import DataService
from src.services import Services


def test_retry_reuses_only_verified_unchanged_checkpoints(tmp_path):
    store=Store(Settings(workspace=tmp_path,_env_file=None))
    sid=store.new_session()['session_id']
    source=tmp_path/'KB'/'values.csv';source.write_text('value\n1\n3\n5\n',encoding='utf-8')
    fid=store.refresh_kb()[0]['file_id']
    task=TaskSpec(session_id=sid,request='mean value report',file_ids=[fid],expected_outputs=['html'])
    store.create_task(task,kind='message')
    analysis=DataService(store).analyze(task,fid,'aggregate',aggregations={'value':['mean']})
    store.update_task(task.task_id,status='failed',error='simulated report failure')
    retry=Services(store).retry(task.task_id,'retry-checkpoint')
    assert analysis.analysis_id in retry['spec']['analysis_ids']
    assert store.recovered_analysis_allowed(TaskSpec.model_validate(retry['spec']),analysis)
    result_path=store.resolve_artifact(analysis.table_ids[0])
    result_path.write_text('tampered',encoding='utf-8')
    assert store.checkpoint_analyses(task.task_id)==[]
    assert not store.recovered_analysis_allowed(TaskSpec.model_validate(retry['spec']),analysis)
