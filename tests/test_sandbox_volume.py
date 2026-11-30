from pathlib import Path
import shutil
import pytest
from src.config import Settings
from src.storage import Store, StoreError
from src.schemas import TaskSpec
from src.sandbox_volume import prepare


def test_staging_copies_only_selected_input_and_uses_subpaths(tmp_path):
    store=Store(Settings(workspace=tmp_path/'workspace',_env_file=None,
        sandbox_shared_volume='test-volume',sandbox_shared_root=tmp_path/'staging'))
    sid=store.new_session()['session_id']
    path=store.root/'input'/sid/'selected.csv';path.parent.mkdir(parents=True);path.write_text('x\n1\n')
    (path.parent/'private.csv').write_text('private')
    file=store.register_file(path,path.name,sid)
    task=TaskSpec(session_id=sid,request='selected',file_ids=[file['file_id']]);store.create_task(task)
    scripts=tmp_path/'scripts';scripts.mkdir();(scripts/'main.py').write_text('pass')
    stage,mounts=prepare(store,task,[dict(file_id=file['file_id'],path='/input/selected.csv')],scripts,'abc')
    try:
        assert [p.name for p in (stage/'input').iterdir()]==['selected.csv']
        assert all('type=bind' not in mount for mount in mounts)
        assert any('volume-subpath=abc/input' in mount and 'readonly' in mount for mount in mounts)
    finally:shutil.rmtree(stage)
