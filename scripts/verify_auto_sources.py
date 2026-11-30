"""Live auto-source acceptance. Requests deliberately omit source IDs."""
import argparse
import csv
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import sys
from uuid import uuid4
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.business_evals import LiveClient, score_scalar
from src.config import get_settings
from src.database.connection import connect
from src.semantic_catalog import metric_definitions
from scripts.verify_semantic_pilot import ORACLES


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8001')
    parser.add_argument('--samples', type=int, default=50, choices=range(6, 61), metavar='6–60')
    parser.add_argument('--paired', action='store_true', help='Alternate each exact question with preselected sources.')
    args = parser.parse_args()
    settings = get_settings()
    with connect(settings, 'olist') as connection, connection.transaction():
        expected = {name: connection.execute(query).fetchone()[0] for name, query in ORACLES.items()}
    client = LiveClient(args.url, settings.root)
    try:
        client.login()
        sid = client.request('sessions', {'title': '自动选源 · 验收'})['session_id']
        if args.paired:
            paired(client, sid, expected, args.samples)
            return

        def run(question, mode='auto', status='succeeded'):
            task, _, seconds = client.run(sid, {'content': question, 'source_mode': mode}, timeout=90)
            assert task['status'] == status, (question, task.get('error'), task.get('final_response'))
            if status == 'succeeded':
                assert task['telemetry']['total_tokens'] == 0, task['telemetry']
            return task, seconds

        with (settings.root / 'KB' / 'winequality-white.csv').open(encoding='utf-8-sig', newline='') as file:
            ph = [Decimal(row['pH']) for row in csv.DictReader(file, delimiter=';')]
        wine, wine_seconds = run('白葡萄酒的平均 pH 值是多少？')
        assert f'{sum(ph)/len(ph):.3f}' in wine['final_response']
        assert wine['source_resolution']['sources'][0]['name'] == 'winequality-white.csv'
        report, report_seconds = run('生成2017年Olist各客户州商品成交额Top5报告')
        original = next(a for a in client.artifacts(report) if a['kind'] == 'report')
        raw = client.download(original)
        assert '结论'.encode() in raw and b'<svg' in raw and b'<table' not in raw
        revision, revision_seconds = run('把上一份Top5报告改成Top3')
        changed = next(a for a in client.artifacts(revision) if a['kind'] == 'report')
        assert changed['artifact_id'] != original['artifact_id']
        assert hashlib.sha256(client.download(original)).digest() == hashlib.sha256(raw).digest()
        assert not any(a['kind'] == 'sql' for a in client.artifacts(revision))
        revised_html = BeautifulSoup(client.download(changed), 'html.parser')
        assert len(revised_html.select('svg [id*=dsmark_]')) == 3
        ambiguous, _ = run('按地区看销售额', status='waiting_user')
        assert len(ambiguous['source_resolution']['choices']) == 2
        for mode in ('none', 'manual'):
            blocked, _ = run('白葡萄酒的平均 pH 值是多少？', mode, status='waiting_user')
            assert blocked['source_resolution']['sources'] == []
        print('Business smoke passed: CSV, report and revision, clarification, manual empty and no data.', flush=True)
        samples = []
        for index in range(args.samples):
            name = list(expected)[index % len(expected)]
            task, seconds = run('Olist ' + name + '是多少？只给最终结论。')
            assert not score_scalar(task, [expected[name]]), task['final_response']
            assert [item['id'] for item in task['source_resolution']['sources']] == ['olist']
            samples.append(dict(task_id=task['task_id'], metric=name, seconds=seconds,
                                source_ms=task['source_resolution']['elapsed_ms']))
            if len(samples) % 10 == 0:
                print(f'{len(samples)}/{args.samples} exact requests checked', flush=True)
        def p95(key):
            return sorted(sample[key] for sample in samples)[math.ceil(len(samples) * .95) - 1]
        summary = dict(session_id=sid, sample_count=len(samples), p95_seconds=p95('seconds'),
            selection_p95_ms=p95('source_ms'), wine_seconds=wine_seconds, report_seconds=report_seconds,
            revision_seconds=revision_seconds, original_report_id=original['artifact_id'],
            revised_report_id=changed['artifact_id'])
        output = ROOT / '.runtime' / ('auto-sources-' + uuid4().hex + '.json')
        output.write_text(json.dumps({**summary, 'samples': samples}, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(summary, ensure_ascii=False))
        print(output.name)
    finally:
        client.client.close()


def paired(client, sid, expected, pairs):
    from statistics import median
    definitions = {metric['name']: metric for metric in metric_definitions()}
    samples = []
    for index in range(pairs):
        name = list(expected)[index % len(expected)]
        question = 'Olist ' + name + '是多少？只给最终结论。'
        requests = {
            'auto': {'content': question, 'source_mode': 'auto'},
            'bound': {'content': question, 'database_source_ids': ['olist'],
                      'database_tables': {'olist': definitions[name]['tables']}},
        }
        row = {'metric': name}
        order = ['auto', 'bound'] if index % 2 == 0 else ['bound', 'auto']
        for method in order:
            task, _, seconds = client.run(sid, requests[method], timeout=60)
            assert not score_scalar(task, [expected[name]]), (method, task.get('error'), task.get('final_response'))
            telemetry = task['telemetry']
            assert telemetry['total_tokens'] == 0
            row[method] = dict(task_id=task['task_id'], end_to_end_seconds=seconds,
                execution_seconds=telemetry['execution_seconds'], queue_seconds=telemetry['queue_seconds'],
                selection_ms=(task.get('source_resolution') or {}).get('elapsed_ms'))
        samples.append(row)
        if len(samples) % 5 == 0:
            print(f'{len(samples)}/{pairs} paired requests checked', flush=True)
    def percentile(mode, field):
        return sorted(row[mode][field] for row in samples)[math.ceil(pairs * .95) - 1]
    summary = dict(session_id=sid, pair_count=pairs, measurements={
        mode: {field + '_p95': percentile(mode, field) for field in
               ('end_to_end_seconds', 'execution_seconds', 'queue_seconds')} for mode in ['auto', 'bound']},
        median_added_execution_seconds=round(median(
            row['auto']['execution_seconds'] - row['bound']['execution_seconds'] for row in samples), 3),
        auto_selection_p95_ms=percentile('auto', 'selection_ms'))
    output = ROOT / '.runtime' / ('auto-sources-paired-' + uuid4().hex + '.json')
    output.write_text(json.dumps({**summary, 'samples': samples}, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False))
    print(output.name)


if __name__ == '__main__':
    main()
