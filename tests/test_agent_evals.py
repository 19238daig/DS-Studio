"""Golden-set regression harness: deterministic agent flows scored end-to-end.

Each case drives run_task with scripted models (no live model calls) and
scores the final answer through src/evals.score_response. Add new cases by
extending GOLDEN — keep expectations on app-rendered text, not internals.
"""
import pytest
from unittest.mock import Mock

from src.agents import run_task
from src.config import Settings
from src.data import DataService
from src.evals import render_report, score_response
from src.schemas import TaskSpec
from src.storage import Store
from test_agents import call, models


GOLDEN_ROWS = 'product,month,amount\nalpha,1月,10\nalpha,2月,30\nbeta,1月,20\n'
AMOUNT_MEAN = '20'   # (10 + 30 + 20) / 3
AMOUNT_MAX = '30'

GOLDEN = [
    {
        'id': 'mean-scalar',
        'request': 'amount的平均值是多少？只给结论',
        'expect': {'contains_all': [AMOUNT_MEAN], 'not_contains': [AMOUNT_MAX, '10']},
    },
    {
        'id': 'row-count',
        'request': '数据有多少行？',
        'expect': {'contains_all': ['3']},
    },
    {
        'id': 'max-scalar',
        'request': 'amount的最大值是多少？只给结论',
        'expect': {'contains_all': [AMOUNT_MAX], 'not_contains': [AMOUNT_MEAN]},
    },
    {
        'id': 'unbound-prose-fallback',
        'request': 'amount的平均值是多少？只给结论',
        'expect': {'contains_all': [AMOUNT_MEAN], 'not_contains': ['999', AMOUNT_MAX]},
    },
]


@pytest.fixture
def golden_env(tmp_path):
    store = Store(Settings(workspace=tmp_path, _env_file=None))
    path = store.root / 'KB' / 'golden.csv'
    path.write_text(GOLDEN_ROWS, encoding='utf-8')
    fid = store.refresh_kb()[0]['file_id']
    return store, fid


def _run_case(store, fid, case):
    """Drive run_task with the scripted flow each golden case needs."""
    task = TaskSpec(session_id=store.new_session()['session_id'], request=case['request'],
                    file_ids=[fid])
    store.create_task(task)
    analysis = DataService(store).analyze(task, fid, 'aggregate', aggregations={'amount': 'mean'})
    aid = analysis.analysis_id
    task.analysis_ids = [aid]
    ref = {'analysis_id': aid, 'metric_key': 'amount_mean'}

    if case['id'] == 'max-scalar':
        # Max rides on the same aggregate analysis via finish_analysis metric_refs.
        analysis.metrics['amount_max'] = float(AMOUNT_MAX)
        store.save_analysis(analysis)  # analyze already persisted; re-save with the extra metric
        ref = {'analysis_id': aid, 'metric_key': 'amount_max'}

    if case['id'] == 'unbound-prose-fallback':
        scripted, factory = models([
            call('finish_analysis', {'answer': '均值为20，另外999条记录。', 'metric_refs': [ref]}),
            call('finish_task', {'intent': 'analysis', 'metric_refs': [ref]}),
        ])
    else:
        scripted, factory = models([
            call('finish_analysis', {'metric_refs': [ref]}),
            call('finish_task', {'intent': 'analysis', 'metric_refs': [ref]}),
        ])
    outcome = run_task(task, store, Mock(), lambda: False, model_factory=factory)
    scored = score_response(outcome.get('final_response', ''), case['expect'])
    return {'id': case['id'], 'passed': scored['passed'], 'failures': scored['failures'],
            'latency_seconds': 0.0, 'request': case['request']}


def test_golden_set_scores_deterministic_agent_flows(golden_env):
    store, fid = golden_env
    results = [_run_case(store, fid, case) for case in GOLDEN]
    assert all(r['passed'] for r in results), render_report(results)
    assert '4/4 通过' in render_report(results)


def test_score_response_reports_each_failure_class():
    expect = {'contains_all': ['20', '1599'], 'not_contains': ['999'], 'regex_all': ['\\*\\*20\\*\\*']}
    scored = score_response('均值是999。', expect)
    assert not scored['passed'] and len(scored['failures']) == 4
    assert score_response('均值 **20**，共 1599 行。', expect)['passed']


def test_render_report_marks_failures():
    report = render_report([
        {'id': 'case-ok', 'passed': True, 'failures': [], 'latency_seconds': 1.0, 'request': 'r1'},
        {'id': 'case-bad', 'passed': False, 'failures': ['缺少「20」'], 'latency_seconds': 2.0, 'request': 'r2'},
    ])
    assert '1/2 通过' in report and '❌ 缺少「20」' in report
