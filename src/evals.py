"""Golden-set regression harness for the agent pipeline.

A case is a dict: {'id', 'request', 'expect': {'contains_all': [...],
'not_contains': [...], 'regex_all': [...]}}. `score_response` checks the
agent's final answer against the expectations; `render_report` produces a
markdown summary (id / passed / failures). Tests drive the pipeline with
scripted deterministic models; scripts/eval_live.py runs the same cases
against the live stack on demand.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


def load_cases(path: str | Path) -> list[dict]:
    cases = json.loads(Path(path).read_text(encoding='utf-8'))
    for case in cases:
        assert case.get('id') and case.get('request') and isinstance(case.get('expect'), dict), \
            f'Invalid eval case: {case.get("id", "<missing id>")}'
    return cases


def score_response(final_response: str, expect: dict) -> dict:
    failures: list[str] = []
    if not final_response.strip():
        failures.append('Empty answer')
    if not any(expect.get(key) for key in ('contains_all', 'regex_all')):
        failures.append('Missing positive ground truth')
    for text in expect.get('contains_all', []):
        if text not in final_response:
            failures.append(f'缺少「{text}」')
    for text in expect.get('not_contains', []):
        if text in final_response:
            failures.append(f'不应出现「{text}」')
    for pattern in expect.get('regex_all', []):
        if not re.search(pattern, final_response):
            failures.append(f'不匹配 /{pattern}/')
    return {'passed': not failures, 'failures': failures}


def render_report(results: list[dict]) -> str:
    lines = ['| 用例 | 结果 | 耗时(秒) | 问题 |', '| --- | --- | --- | --- |']
    for item in results:
        mark = '✅' if item['passed'] else '❌'
        detail = '' if item['passed'] else '；'.join(item['failures'])[:80]
        lines.append(f"| {item['id']} | {mark} {detail} | {item.get('latency_seconds', 0):.1f} | "
                     f"{item.get('request', '')[:40]} |")
    passed = sum(1 for r in results if r['passed'])
    lines.insert(2, f'**{passed}/{len(results)} 通过**')
    return '\n'.join(lines)
