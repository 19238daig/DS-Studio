"""Retrieval quality metrics (recall@k / MRR / nDCG@k) over labeled cases.

A case is a dict: {'id', 'query', 'expect_texts': [...], 'k': optional int}.
`expect_texts` are distinctive substrings of the chunks the query SHOULD
retrieve; a retrieved chunk counts as relevant to an expectation when the
expectation text appears in the chunk body. Substring matching keeps the
dataset robust to chunking changes while staying reviewer-verifiable.

The retriever is any callable (query, k) -> list of {'text': str, ...}.
`scripts/eval_retrieval.py` drives this against the live KB; tests drive it
against deterministic fixtures so the thresholds act as CI regression gates.
"""
from __future__ import annotations

import json
import math
from pathlib import Path


def load_cases(path: str | Path) -> list[dict]:
    cases = json.loads(Path(path).read_text(encoding='utf-8'))
    for case in cases:
        assert case.get('id') and case.get('query'), f"Invalid eval case: {case.get('id', '<missing id>')}"
        expects = case.get('expect_texts')
        if case.get('qrels'):
            assert all(isinstance(k,str) and isinstance(v,int) and 0 <= v <= 4 for k,v in case['qrels'].items())
            continue
        assert isinstance(expects, list) and expects and all(isinstance(x, str) and x for x in expects), \
            f"Case {case['id']} must list non-empty expect_texts"
    return cases


def _matched_expectations(chunk_text: str, expect_texts: list[str]) -> frozenset[int]:
    body = str(chunk_text or '')
    return frozenset(i for i, text in enumerate(expect_texts) if text in body)


def evaluate_case(case: dict, retriever) -> dict:
    """Score one case: recall@k, reciprocal rank and nDCG@k (binary relevance)."""
    if case.get('qrels'):
        return evaluate_qrels(case, retriever)
    k = int(case.get('k', 6))
    expect_texts = case['expect_texts']
    if k < 1 or not expect_texts:
        raise ValueError('Evaluation requires positive k and non-empty expectations')
    hits = (retriever(case['query'], k) or [])[:k]
    ranks: list[int] = []  # 1-based ranks of chunks matching any expectation
    matched: set[int] = set()
    for rank, chunk in enumerate(hits, start=1):
        found = _matched_expectations(chunk.get('text', ''), expect_texts)
        new = found - matched
        if new:
            ranks.extend([rank] * len(new))
            matched |= new
    recall = len(matched) / len(expect_texts)
    mrr = 1.0 / ranks[0] if ranks else 0.0
    # Novel fact gain; duplicate chunks cannot earn the same relevance twice.
    dcg = sum(1.0 / math.log2(rank + 1) for rank in sorted(set(ranks)))
    ideal = min(len(expect_texts), k)
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal + 1)) or 1.0
    return {'id': case['id'], 'query': case['query'], 'k': k,
            'ranking_metric': 'novel_fact_discount_proxy',
            'recall': round(recall, 4), 'mrr': round(mrr, 4), 'ndcg': round(dcg / idcg, 4),
            'matched': len(matched), 'expected': len(expect_texts),
            'first_hit_rank': ranks[0] if ranks else None,
            'retrieved': len(hits)}


def evaluate_qrels(case: dict, retriever) -> dict:
    """Standard graded document nDCG; fixed chunk IDs and independently labeled qrels."""
    k = int(case.get('k', 6))
    qrels = case['qrels']
    if (k < 1 or not isinstance(qrels, dict) or not qrels
            or not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 4 for v in qrels.values())
            or not any(v > 0 for v in qrels.values())):
        raise ValueError('qrels requires positive k and at least one relevant document')
    hits, seen = [], set()
    for chunk in retriever(case['query'], k) or []:
        identifier = chunk.get('chunk_id') or chunk.get('doc_id')
        if not identifier:
            raise ValueError('Document ranking evaluation requires stable chunk_id/doc_id')
        if identifier not in seen:
            seen.add(identifier)
            hits.append(identifier)
        if len(hits) == k:
            break
    grades = [qrels.get(identifier, 0) for identifier in hits]
    def dcg(values):
        return sum((2 ** grade - 1) / math.log2(rank + 2) for rank, grade in enumerate(values))
    ideal = dcg(sorted(qrels.values(), reverse=True)[:k])
    ranks = [rank for rank, grade in enumerate(grades, 1) if grade > 0]
    matched = len(ranks)
    expected = sum(v > 0 for v in qrels.values())
    return dict(id=case['id'], query=case['query'], k=k, ranking_metric='graded_document_ndcg',
                recall=round(matched / expected, 4), mrr=round(1 / ranks[0], 4) if ranks else 0.,
                ndcg=round(dcg(grades) / ideal, 4), matched=matched, expected=expected,
                first_hit_rank=ranks[0] if ranks else None, retrieved=len(hits))


def evaluate_cases(cases: list[dict], retriever) -> list[dict]:
    return [evaluate_case(case, retriever) for case in cases]


def aggregate(results: list[dict]) -> dict:
    count = len(results) or 1
    return {'cases': len(results),
            'mean_recall': round(sum(r['recall'] for r in results) / count, 4),
            'mean_mrr': round(sum(r['mrr'] for r in results) / count, 4),
            'mean_ndcg': round(sum(r['ndcg'] for r in results) / count, 4),
            'cases_with_hit': sum(1 for r in results if r['first_hit_rank'])}


def render_report(results: list[dict]) -> str:
    totals = aggregate(results)
    lines = ['| 用例 | recall@k | MRR | nDCG@k | 命中/期望 | 首位排名 |',
             '| --- | --- | --- | --- | --- | --- |']
    for r in results:
        rank = r['first_hit_rank'] if r['first_hit_rank'] else '-'
        lines.append(f"| {r['id']} | {r['recall']:.2f} | {r['mrr']:.2f} | {r['ndcg']:.2f} | "
                     f"{r['matched']}/{r['expected']} | {rank} |")
    lines.insert(2, f"**均値 recall={totals['mean_recall']:.2f} MRR={totals['mean_mrr']:.2f} "
                    f"nDCG={totals['mean_ndcg']:.2f}（{totals['cases_with_hit']}/{totals['cases']} 例有命中）**")
    return '\n'.join(lines)
