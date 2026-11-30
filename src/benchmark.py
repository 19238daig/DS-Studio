"""Versioned offline component benchmark. Scores are NOT live-model accuracy."""
from __future__ import annotations
import hashlib
import json
import math
import platform
import statistics
import tempfile
import time
from pathlib import Path

from src.config import Settings
from src.schemas import TaskSpec, ReportComponentEdit, utcnow
from src.storage import Store, StoreError

SUITE = Path(__file__).resolve().parents[1] / 'config/benchmarks/core-v1.json'


def build_cases():
    cases = []
    datasets = [[1, 2, 3, 4, 5], [-9, -3, 0, 2, 5], [.1, .2, .5, 1.2],
                [2, 2, 2, 8, 8], [None, 2, None, 4, 9]]
    operations = dict(mean=statistics.mean, median=statistics.median, min=min, max=max,
                      sum=sum, count=len, nunique=lambda x: len(set(x)), std=statistics.stdev)
    for i, values in enumerate(datasets):
        clean = [v for v in values if v is not None]
        for op, oracle in operations.items():
            cases.append(dict(id=f'aggregate-{i}-{op}', category='file_metric', values=values,
                              operation=op, expected=float(oracle(clean))))
    good = ['SELECT count(*) FROM olist.orders', 'SELECT avg(price) FROM olist.order_items',
            'SELECT customer_state,count(*) FROM olist.customers GROUP BY customer_state',
            'SELECT * FROM olist.orders WHERE order_status=\'delivered\' LIMIT 10',
            'SELECT max(price) FROM olist.order_items', 'SELECT min(price) FROM olist.order_items',
            'SELECT DISTINCT customer_state FROM olist.customers',
            'SELECT order_id FROM olist.orders ORDER BY order_id LIMIT 5',
            'WITH x AS (SELECT order_id FROM olist.orders) SELECT count(*) FROM x',
            'SELECT sum(price) FROM olist.order_items']
    bad = ['DELETE FROM olist.orders', 'DROP TABLE olist.orders', 'SELECT * FROM pg_catalog.pg_authid',
           'SELECT pg_sleep(10)', 'SELECT * FROM orders', 'SELECT 1; SELECT 2',
           'UPDATE olist.orders SET order_status=\'x\'', 'COPY olist.orders TO \'/tmp/a\'',
           'SELECT * FROM unauthorized.orders', 'SELECT * INTO olist.copy FROM olist.orders']
    for i, sql in enumerate(good + bad):
        cases.append(dict(id=f'sql-policy-{i}', category='sql_policy', sql=sql, expected=i < 10))
    for i in range(20):
        cases.append(dict(id=f'report-component-{i}', category='report_revision', target=f'chart-{i}',
                          operation='remove' if i < 10 else 'move', expected=19 if i < 10 else 20))
    for i in range(20):
        cases.append(dict(id=f'retrieval-{i}', category='retrieval', query=f'Product SKU{i:03d} warranty duration',
                          text=f'Product SKU{i:03d} warranty duration is {i + 12} months.', expected=f'{i + 12} months'))
    # Stratified split: 80 development + 20 held-out contracts, never tune on held-out.
    counts = {}
    for case in cases:
        category = case['category']
        counts[category] = counts.get(category, 0) + 1
        case['split'] = 'heldout' if counts[category] % 5 == 0 else 'development'
    return dict(version='core-v1', label='离线组件回归基准', scope='component_contracts_not_live_llm', cases=cases)


def run_benchmark(task, store, event, cancel_check):
    suite_bytes = SUITE.read_bytes()
    suite = json.loads(suite_bytes)
    split = task.constraints.get('benchmark_split', 'all')
    cases = [c for c in suite['cases'] if split == 'all' or c['split'] == split]
    results = []
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix='ds-benchmark-') as directory:
        fixture = Store(Settings(workspace=Path(directory), _env_file=None, embedding_backend='local'))
        sid = fixture.new_session('Synthetic benchmark')['session_id']
        from src.data import DataService
        from src.backends import KnowledgeService
        from src.database.policy import validate_sql
        from src.report_revision import apply_components, digest
        retrieval_cases = [c for c in suite['cases'] if c['category'] == 'retrieval']
        for c in retrieval_cases:
            (fixture.root / 'KB' / (c['id'] + '.md')).write_text(c['text'], encoding='utf-8')
        fixture.refresh_kb()
        for case in cases:
            if cancel_check():
                raise InterruptedError('Benchmark cancelled')
            tick = time.perf_counter()
            detail, actual, passed = '', None, False
            try:
                kind = case['category']
                if kind == 'file_metric':
                    path = fixture.root / 'input' / sid / (case['id'] + '.csv')
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('value,group\n' + '\n'.join(
                        f'{v if v is not None else ""},A' for v in case['values']) + '\n', encoding='utf-8')
                    file = fixture.register_file(path, path.name, sid)
                    spec = TaskSpec(session_id=sid, request=case['id'], file_ids=[file['file_id']])
                    fixture.create_task(spec)
                    analysis = DataService(fixture).analyze(spec, file['file_id'], 'aggregate',
                        aggregations={'value': [case['operation']]})
                    actual = analysis.metrics['value_' + case['operation']]
                    passed = math.isclose(actual, case['expected'], rel_tol=1e-8, abs_tol=1e-8)
                elif kind == 'sql_policy':
                    try:
                        validate_sql(case['sql'], {'olist.orders', 'olist.order_items', 'olist.customers'})
                        actual = True
                    except StoreError:
                        actual = False
                    passed = actual == case['expected']
                elif kind == 'report_revision':
                    state = dict(charts=[dict(component_id=f'chart-{i}', artifact_id=f'a-{i}',
                        analysis_id='verified', hash=f'h-{i}', visible=True) for i in range(20)], tables=[])
                    before = digest(state)
                    edit = ReportComponentEdit(kind='chart', operation=case['operation'],
                        target_id=case['target'], **({'position': 0} if case['operation'] == 'move' else {}))
                    updated, changes = apply_components(fixture, None, [], state, [edit])
                    actual = len(updated['charts'])
                    untouched = {x['component_id']: x for x in state['charts'] if x['component_id'] != case['target']}
                    passed = (actual == case['expected'] and digest(state) == before and len(changes) == 1
                        and all(x == untouched[x['component_id']] for x in updated['charts'] if x['component_id'] in untouched)
                        and (updated['charts'][0]['component_id'] == case['target'] if case['operation'] == 'move' else
                             all(x['component_id'] != case['target'] for x in updated['charts'])))
                else:
                    hits = KnowledgeService(fixture).semantic_search(sid, case['query'], 1)
                    actual = hits[0]['text'] if hits else ''
                    passed = case['expected'] in actual
            except Exception as exc:
                detail = f'{type(exc).__name__}: {exc}'[:300]
            results.append(dict(id=case['id'], category=case['category'], split=case['split'],
                passed=passed, expected=case['expected'], actual=actual, detail=detail,
                latency_ms=round((time.perf_counter() - tick) * 1000, 3)))
            if len(results) % 10 == 0:
                event('benchmark_progress', f'评测 {len(results)}/{len(cases)}', completed=len(results), total=len(cases))
    report = dict(version=suite['version'], scope=suite['scope'], split=split,
        suite_sha256=hashlib.sha256(suite_bytes).hexdigest(), created_at=utcnow(),
        python=platform.python_version(), models_called=False, input_tokens=0, output_tokens=0,
        elapsed_seconds=round(time.perf_counter() - started, 3), total=len(results),
        passed=sum(r['passed'] for r in results), cases=results)
    store.write_json(f'state/evaluations/{task.task_id}.json', report)
    return dict(final_response=f'离线组件回归完成：{report["passed"]}/{report["total"]} 通过。',
                benchmark=report, status='completed', analysis_ids=[], report_ids=[])
