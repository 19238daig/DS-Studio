"""Opt-in live evaluation: run the golden set against the running local stack.

Usage:  .venv/Scripts/python.exe scripts/eval_live.py [--base http://127.0.0.1:8000]
        [--only id1,id2] [--report docs/eval-report.md]

Requires the workbench to be running (scripts/start.ps1) and a KB fixture file
named golden.csv (product,month,amount columns) placed in KB/ beforehand. Each
case submits a real session message and scores the final answer — this calls
the configured model service and may produce provider costs.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request

from src.evals import render_report, score_response

GOLDEN = [
    {'id': 'live-mean', 'request': 'golden.csv 中 amount 的平均值是多少？只给结论',
     'expect': {'contains_all': []}},  # fill expected values from your own data
    {'id': 'live-count', 'request': 'golden.csv 有多少行数据？',
     'expect': {'contains_all': []}},
]


def api(base: str, path: str, method: str = 'GET', payload=None):
    req = urllib.request.Request(base.rstrip('/') + '/api/v1' + path,
                                 data=json.dumps(payload).encode() if payload else None,
                                 method=method,
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
        return json.loads(body) if body else {}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', default='http://127.0.0.1:8000')
    parser.add_argument('--only', default='')
    parser.add_argument('--report', default='')
    args = parser.parse_args()
    only = {x.strip() for x in args.only.split(',') if x.strip()}

    files = api(args.base, '/kb/files')['items']
    target = next((f for f in files if f['name'] == 'golden.csv'), None)
    if target is None:
        raise SystemExit('KB/ 中没有 golden.csv —— 请先放置评测数据文件')

    results = []
    for case in GOLDEN:
        if only and case['id'] not in only:
            continue
        session = api(args.base, '/sessions', 'POST', {})
        started = time.perf_counter()
        tid = api(f"/sessions/{session['session_id']}/messages", 'POST',
                  {'content': case['request'], 'file_ids': [target['file_id']]})['task_id']
        while True:
            time.sleep(2)
            task = api(f'/tasks/{tid}')
            if task['status'] in {'succeeded', 'failed', 'cancelled', 'waiting_user'}:
                break
        latency = time.perf_counter() - started
        scored = score_response(task.get('final_response') or '', case['expect'])
        results.append({'id': case['id'], 'passed': scored['passed'], 'failures': scored['failures'],
                        'latency_seconds': latency, 'request': case['request'],
                        'status': task['status']})
    print(render_report(results))
    print(f"tokens 合计: {sum((r.get('tokens') or 0) for r in results)}")
    if args.report:
        with open(args.report, 'w', encoding='utf-8') as stream:
            stream.write(render_report(results) + '\n')
        print('report written:', args.report)


if __name__ == '__main__':
    main()
