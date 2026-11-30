from pathlib import Path
from collections import Counter
from src.benchmark import build_cases, run_benchmark
from src.config import Settings
from src.schemas import TaskSpec
from src.storage import Store


def test_versioned_benchmark_runs_real_components(tmp_path):
    store = Store(Settings(workspace=tmp_path, _env_file=None))
    task = TaskSpec(session_id=store.new_session()['session_id'], request='benchmark')
    result = run_benchmark(task, store, lambda *a, **kw: None, lambda: False)['benchmark']
    assert result['total'] == 100
    failures = [c for c in result['cases'] if not c['passed']]
    assert not failures, failures
    assert result['models_called'] is False
    assert Counter(c['split'] for c in build_cases()['cases']) == {'development': 80, 'heldout': 20}
