"""Named-volume staging for containerized Workers without host path translation.

Only selected inputs enter each per-execution directory. Sibling containers
mount volume subpaths, never the whole application workspace.
"""
import re
import shutil
from pathlib import Path, PurePosixPath
from src.storage import StoreError


def prepare(store, task, manifest, scripts, execution_id):
    volume = store.settings.sandbox_shared_volume
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,120}', volume):
        raise StoreError('Invalid sandbox volume name', 422)
    root = Path(store.settings.sandbox_shared_root).resolve()
    stage = root / execution_id
    stage.mkdir(parents=True, exist_ok=False)
    try:
        shutil.copytree(scripts, stage / 'script')
        for group in ('input', 'previous_output', 'output'):
            (stage / group).mkdir()
        (stage / 'output').chmod(0o777)
        for record in manifest:
            target = PurePosixPath(record['path'])
            if len(target.parts) != 3 or target.parts[1] not in {'input', 'previous_output'} or target.name in {'.', '..'}:
                raise StoreError('Invalid sandbox input path', 422)
            source = (store.resolve_artifact(record['result_artifact_id']) if record.get('source_type') == 'database'
                      else store.resolve_file(record['file_id'], task.session_id))
            shutil.copyfile(source, stage / target.parts[1] / target.name)
        mounts = []
        for group in ('script', 'input', 'previous_output', 'output'):
            readonly = ',readonly' if group != 'output' else ''
            mounts += ['--mount', f'type=volume,src={volume},volume-subpath={execution_id}/{group},volume-nocopy,dst=/{group}{readonly}']
        return stage, mounts
    except BaseException:
        shutil.rmtree(stage)
        raise
