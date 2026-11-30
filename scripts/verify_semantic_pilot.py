"""Run deterministic checks against the local workbench and a read-only SQL oracle."""
import argparse
import csv
from decimal import Decimal
import io
import json
from pathlib import Path
import sys
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.business_evals import LiveClient, score_scalar
from src.config import get_settings
from src.database.connection import connect


ORACLES = {
    '已交付订单数': "SELECT count(*) FROM olist.orders WHERE order_status='delivered'",
    '已交付商品成交额': "SELECT sum(i.price) FROM olist.order_items i WHERE EXISTS "
                     "(SELECT 1 FROM olist.orders o WHERE o.order_id=i.order_id AND o.order_status='delivered')",
    '已交付订单运费': "SELECT sum(i.freight_value) FROM olist.order_items i WHERE EXISTS "
                     "(SELECT 1 FROM olist.orders o WHERE o.order_id=i.order_id AND o.order_status='delivered')",
    '已交付订单支付额': "SELECT sum(p.payment_value) FROM olist.order_payments p WHERE EXISTS "
                       "(SELECT 1 FROM olist.orders o WHERE o.order_id=p.order_id AND o.order_status='delivered')",
    '已交付订单独立客户数': "SELECT count(DISTINCT c.customer_unique_id) FROM olist.customers c WHERE EXISTS "
                         "(SELECT 1 FROM olist.orders o WHERE o.customer_id=c.customer_id AND o.order_status='delivered')",
    '已交付商品客单价': "SELECT sum(x.total)/count(*) FROM "
                     "(SELECT sum(i.price) AS total FROM olist.orders o JOIN olist.order_items i USING(order_id) "
                     "WHERE o.order_status='delivered' GROUP BY o.order_id) x",
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8001')
    parser.add_argument('--metric-samples', type=int, default=6, choices=range(6, 61), metavar='6–60')
    parser.add_argument('--publish', action='store_true', help='Register the completed run in the local workbench')
    args = parser.parse_args()
    settings = get_settings()
    with connect(settings, 'olist') as connection, connection.transaction():
        expected = {name: connection.execute(query).fetchone()[0] for name, query in ORACLES.items()}
        states = connection.execute("""
            SELECT c.customer_state, sum(i.price) AS amount
            FROM olist.order_items i JOIN olist.orders o USING(order_id)
            JOIN olist.customers c USING(customer_id)
            WHERE o.order_status='delivered' AND o.order_purchase_timestamp >= '2017-01-01'
                AND o.order_purchase_timestamp < '2018-01-01'
            GROUP BY c.customer_state ORDER BY amount DESC,c.customer_state ASC LIMIT 5
        """).fetchall()
        payment_by_state = dict(connection.execute("""
            SELECT c.customer_state, sum(p.payment_value)
            FROM olist.order_payments p JOIN olist.orders o USING(order_id)
            JOIN olist.customers c USING(customer_id)
            WHERE o.order_status='delivered' AND o.order_purchase_timestamp >= '2017-01-01'
                AND o.order_purchase_timestamp < '2018-01-01' GROUP BY c.customer_state
        """).fetchall())
    client = LiveClient(args.url, settings.root)
    try:
        client.login()
        session = client.request('sessions', {'title': '语义层 · Olist 验收'})
        sid = session['session_id']
        samples = []
        for pos in range(args.metric_samples):
            name = list(expected)[pos % len(expected)]
            task, _, seconds = client.run(sid, {'content': 'Olist ' + name + '是多少？只给结论。',
                                                 'database_source_ids': ['olist']}, timeout=45)
            assert not score_scalar(task, [expected[name]]), (name, task.get('error'), task.get('final_response'))
            assert task['telemetry']['total_tokens'] == 0
            samples.append({'metric': name, 'value': str(expected[name]), 'seconds': seconds,
                            'task_id': task['task_id'], 'tokens': 0})
        started = perf_counter()
        response = client.request(f'sessions/{sid}/semantic/query', {
            'query': {'metric_ids': ['delivered_item_gmv', 'delivered_payment_total'],
                'dimensions': ['customer_state'], 'order_by': 'delivered_item_gmv', 'limit': 5,
                'start_date': '2017-01-01', 'end_date': '2018-01-01'}, 'html_report': True})
        tid = response['task_id']
        import time
        while perf_counter() - started < 90:
            report = client.request(f'tasks/{tid}')
            if report['status'] not in {'queued', 'running'}:
                break
            time.sleep(.4)
        assert report['status'] == 'succeeded', report.get('error')
        report_seconds = round(perf_counter() - started, 3)
        assert report['telemetry']['total_tokens'] == 0
        artifacts = client.artifacts(report)
        table = next(a for a in artifacts if a['kind'] == 'table' and a['name'] == 'result.csv')
        contents = client.download(table).decode('utf-8-sig')
        rows = list(csv.DictReader(io.StringIO(contents)))
        assert [(row['customer_state'], Decimal(row['delivered_item_gmv']), Decimal(row['delivered_payment_total']))
            for row in rows] == [(state, value, payment_by_state[state]) for state, value in states]
        html = next(a for a in artifacts if a['kind'] == 'report' and a['name'].endswith('.html'))
        report_text = client.download(html).decode('utf-8')
        assert '<svg' in report_text and '结论' in report_text and '<table' not in report_text
        evidence = client.request(f'tasks/{tid}/semantic-evidence')
        assert evidence['items'] and all(item['result_sha256'] == table['hash'] for item in evidence['items'])
        impact = client.request(f'sessions/{sid}/semantic/impact?metric_id=delivered_item_gmv')
        assert html['artifact_id'] in {item['artifact_id'] for item in impact['items']}
        times = sorted(sample['seconds'] for sample in samples)
        from math import ceil
        result = {'session_id': sid, 'samples': samples, 'metric_p95_seconds': times[ceil(len(times)*.95)-1],
                  'report': {'task_id': tid, 'artifact_id': html['artifact_id'], 'elapsed_seconds': report_seconds, 'tokens': 0}}
        if args.publish:
            from src.schemas import TaskSpec, utcnow
            from src.storage import Store
            store = Store(settings)
            with store.lock:
                store.get_session(sid)
                task = store.create_task(TaskSpec(session_id=sid, request='Olist 语义层真实业务验收',
                    intent='semantic_evaluation'), kind='semantic_evaluation')
                store.write_json(f"state/evaluations/{task['task_id']}.json", result)
                store.update_task(task['task_id'], status='succeeded', stage='succeeded',
                    finished_at=utcnow(), result={'status': 'completed'})
        output = ROOT / '.runtime' / ('semantic-pilot-' + uuid4().hex + '.json')
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({k: v for k, v in result.items() if k != 'samples'}, ensure_ascii=True))
        print(output.name)
    finally:
        client.client.close()


if __name__ == '__main__':
    main()
