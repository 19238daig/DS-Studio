"""Opt-in live evaluation: run the golden set against the running local stack.

Usage:  .venv/Scripts/python.exe scripts/eval_live.py [--base http://127.0.0.1:8000]
        [--only id1,id2] [--report docs/eval-report.md]

Requires the workbench to be running. Authenticates with local credentials or
DS_TEST_USERNAME/DS_TEST_PASSWORD. Use --file for a real KB file or --source
for an authorized PostgreSQL source. Calls the configured model service.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import get_settings
from src.evals import render_report, score_response
from src.llm_judge import build_judge_model, judge_answer, render_judge_summary
from src.business_evals import LiveClient

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', default='http://127.0.0.1:8000')
    parser.add_argument('--only', default='')
    parser.add_argument('--report', default='')
    parser.add_argument('--cases', required=True, help='JSON cases with non-empty positive ground truth')
    parser.add_argument('--timeout', type=int, default=600)
    parser.add_argument('--file', default='', help='Exact KB filename; default golden.csv only when no source is selected')
    parser.add_argument('--source', default='', help='Configured database source, e.g. olist')
    parser.add_argument('--judge', action='store_true',
                        help='LLM-as-judge 评审最终回答（faithfulness/编造检测），使用配置的模型服务')
    args = parser.parse_args()
    from src.evals import load_cases
    cases = load_cases(args.cases)
    if any(not any(c['expect'].get(k) for k in ('contains_all', 'regex_all')) for c in cases):
        raise SystemExit('All cases require positive ground truth')
    only = {x.strip() for x in args.only.split(',') if x.strip()}

    client = LiveClient(args.base, get_settings().root)
    client.login()
    api_call = lambda path, payload=None: client.request(path.lstrip('/'), payload)
    file_name = args.file or ('' if args.source else 'golden.csv')
    target = None
    if file_name:
        files = api_call('/kb/files')['items']
        target = next((f for f in files if f['name'] == file_name), None)
        if target is None:
            raise SystemExit('KB 中没有指定文件：' + file_name)

    judge_model = build_judge_model(get_settings()) if args.judge else None
    verdicts = []
    results = []
    for case in cases:
        if only and case['id'] not in only:
            continue
        session = api_call('/sessions', {'title': '真实问答验收 · ' + case['id']})
        payload = {'content':case['request'], 'file_ids':[target['file_id']] if target else []}
        if args.source:
            payload['database_source_ids'] = [args.source]
        try:
            task, _, latency = client.run(session['session_id'], payload, args.timeout)
        except TimeoutError:
            task, latency = dict(status='timed_out', final_response=''), args.timeout
        answer = task.get('final_response') or (task.get('result') or {}).get('final_response') or ''
        scored = score_response(answer, case['expect'])
        if task['status'] != 'succeeded':
            scored['passed'] = False
            scored['failures'].append('Task status: ' + task['status'])
        results.append({'id': case['id'], 'passed': scored['passed'], 'failures': scored['failures'],
                        'latency_seconds': latency, 'request': case['request'],
                        'status': task['status'], 'answer': answer,
                        'tokens': (task.get('telemetry') or {}).get('total_tokens')})
        if judge_model is not None:
            verdict = judge_answer(judge_model, case['request'], answer,
                                   expect_hints=case['expect'].get('contains_all', []))
            verdicts.append(verdict)
            print(f"  judge[{case['id']}]: faithfulness={verdict['faithfulness']} "
                  f"fabrication={verdict['fabrication']} issues={verdict['issues']}")
    print(render_report(results))
    if judge_model is not None:
        print(render_judge_summary(verdicts))
    known = [r['tokens'] for r in results if r['tokens'] is not None]
    client.client.close()
    print(f"tokens recorded: {sum(known)}; unknown cases: {len(results) - len(known)}")
    if args.report:
        with open(args.report, 'w', encoding='utf-8') as stream:
            stream.write(render_report(results) + '\n')
        print('report written:', args.report)
    if not results or any(not r['passed'] for r in results):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
