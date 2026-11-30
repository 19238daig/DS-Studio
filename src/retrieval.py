"""Dependency-free lexical retrieval: CJK-aware BM25 and RRF fusion.

BM25 supplies a real sparse ranking signal (term frequency, inverse document
frequency and document-length normalization). RRF combines dense and sparse
ranked lists without comparing their incompatible raw score ranges.
"""
from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN = re.compile(r'[a-zA-Z0-9_]+|[\u4e00-\u9fff]')


def tokenize(text: str) -> list[str]:
    """Latin words plus CJK characters; Chinese needs no whitespace assumption."""
    return _TOKEN.findall(str(text or '').casefold())


def bm25_scores(query: str, documents: list[str], *, k1: float = 1.5, b: float = 0.75) -> list[float]:
    """Return one non-negative BM25 score per document, in input order."""
    if not documents:
        return []
    query_terms = set(tokenize(query))
    if not query_terms:
        return [0.0] * len(documents)
    tokenized = [tokenize(document) for document in documents]
    frequencies = [Counter(tokens) for tokens in tokenized]
    lengths = [len(tokens) for tokens in tokenized]
    average_length = sum(lengths) / len(documents) or 1.0
    document_frequency = {term: sum(term in counts for counts in frequencies) for term in query_terms}
    scores = []
    for counts, length in zip(frequencies, lengths):
        score = 0.0
        for term in query_terms:
            df = document_frequency[term]
            if not df:
                continue
            idf = math.log(1.0 + (len(documents) - df + 0.5) / (df + 0.5))
            tf = counts.get(term, 0)
            denominator = tf + k1 * (1.0 - b + b * length / average_length)
            score += idf * tf * (k1 + 1.0) / denominator if denominator else 0.0
        scores.append(score)
    return scores


def reciprocal_rank_fusion(rankings: list[list[str]], *, rrf_k: int = 60) -> dict[str, float]:
    """Fuse ranked document IDs: score(doc) = sum(1 / (rrf_k + rank))."""
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (rrf_k + rank)
    return fused
