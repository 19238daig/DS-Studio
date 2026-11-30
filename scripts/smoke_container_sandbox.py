"""Run inside the application container with its private sandbox volume mounted.

Exercises real Docker-in-Worker execution, never a model or a business dataset.
"""
import json
from pathlib import Path
import tempfile
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.config import Settings
from src.storage import Store
from src.schemas import TaskSpec
from src.execution import DockerExecutor


def main():
    with tempfile.TemporaryDirectory(prefix='ds-sandbox-smoke-') as directory:
        store = Store(Settings(workspace=Path(directory),_env_file=None,
            sandbox_shared_volume=__import__('os').environ['SANDBOX_SHARED_VOLUME'],
            sandbox_shared_root=Path('/sandbox'),embedding_backend='local'))
        sid = store.new_session()['session_id']
        path = store.root / 'input' / sid / 'values.csv'
        path.parent.mkdir(parents=True)
        path.write_text('value\n1\n3\n5\n',encoding='utf-8')
        file = store.register_file(path,path.name,sid)
        task = TaskSpec(session_id=sid,request='synthetic mean',file_ids=[file['file_id']])
        store.create_task(task)
        code = '''import json, pathlib, os
import pandas as pd
import matplotlib.pyplot as plt
assert os.environ.get('API_KEY') is None
manifest = json.loads(pathlib.Path('/script/input_manifest.json').read_text())
values = pd.read_csv(manifest[0]['path'])['value']
fig, ax = plt.subplots()
ax.bar(['A','B','C'], values)
ax.set_title('Synthetic values')
fig.savefig('/output/values.svg')
pathlib.Path('/output/result.json').write_text(json.dumps({
 'metrics': {'mean': float(values.mean())}, 'metric_definitions': {'mean': 'Mean of all synthetic values'},
 'tables': [], 'charts': ['values.svg'], 'findings': [], 'limitations': []}, allow_nan=False))
'''
        analysis = DockerExecutor(store).run_python(task, code)
        assert analysis.metrics['mean'] == 3
        assert store.resolve_artifact(analysis.chart_ids[0]).suffix == '.svg'
        assert not list(Path('/sandbox').iterdir()), 'Staging data must be cleaned'
        print(json.dumps(dict(sandbox_verified=True,mean=analysis.metrics['mean'],svg=True,staging_cleaned=True)))


if __name__ == '__main__':
    main()
