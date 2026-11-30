"""Run retrieval quality metrics (recall@k / MRR / nDCG@k) against the local KB.

Usage:  .venv/Scripts/python.exe scripts/eval_retrieval.py
        [--cases tests/evals/retrieval_cases.json] [--report docs/retrieval-eval-report.md]
        [--min-recall 0.9] [--min-mrr 0.8]

No model service is required; embedding uses the configured backend (Ollama
bge-m3 when reachable, deterministic local fallback otherwise). Write your own
case file for your real KB - each case lists distinctive substrings of the
chunks a query should retrieve. Exit code 1 fails the quality gate, so this
works as a CI/local regression check.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.backends import KnowledgeService
from src.config import get_settings
from src.retrieval_evals import aggregate, evaluate_cases, load_cases, render_report
from src.storage import Store


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--cases', default='tests/evals/retrieval_cases.json')
    parser.add_argument('--report', default='')
    parser.add_argument('--min-recall', type=float, default=0.9)
    parser.add_argument('--min-mrr', type=float, default=0.8)
    args = parser.parse_args()

    cases = load_cases(args.cases)
    store = Store(get_settings())
    # KB files are session-independent; reuse the newest session or create one.
    sessions = store.list_sessions()
    session_id = sessions[-1]['session_id'] if sessions else store.new_session()['session_id']
    service = KnowledgeService(store)
    kb_count = sum(1 for f in store.list_files(session_id) if f['source'] == 'kb')
    if not kb_count:
        print('KB/ 中没有已登记的知识库文件，检索结果将为空。')
    print(f'embedding backend: auto (Ollama bge-m3 when reachable, else local n-gram)')
    print(f'session: {session_id}  KB files: {kb_count}  cases: {len(cases)}')

    retriever = lambda query, k: service.semantic_search(session_id, query, limit=k)
    results = evaluate_cases(cases, retriever)
    totals = aggregate(results)
    report = render_report(results)
    print(report)

    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(report + '\n', encoding='utf-8')
        print('report written:', args.report)

    failed = []
    if totals['mean_recall'] < args.min_recall:
        failed.append(f"mean recall {totals['mean_recall']} < {args.min_recall}")
    if totals['mean_mrr'] < args.min_mrr:
        failed.append(f"mean MRR {totals['mean_mrr']} < {args.min_mrr}")
    if failed:
        print('QUALITY GATE FAILED:', '; '.join(failed))
        return 1
    print(f"quality gate passed (recall>={args.min_recall}, MRR>={args.min_mrr})")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
