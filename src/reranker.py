"""Local cross-encoder reranker (bge-reranker-v2-m3 family).

Enabled by pointing RERANKER_MODEL_PATH at a local HF snapshot directory
(the model loads lazily on first use and stays cached). When the path is
empty or loading fails, rerank() reports unavailable=False and callers keep
their pre-rerank ordering — retrieval degrades gracefully, never fails.
"""
from __future__ import annotations

import threading

_CACHED: dict[str, object] = {}
_LOCK = threading.Lock()


def get_reranker(settings) -> object | None:
    """Load and cache the CrossEncoder from RERANKER_MODEL_PATH (None = off)."""
    path = str(getattr(settings, 'reranker_model_path', '') or '').strip()
    if not path:
        return None
    with _LOCK:
        if path not in _CACHED:
            try:
                from sentence_transformers import CrossEncoder
                _CACHED[path] = CrossEncoder(path)
            except Exception:
                _CACHED[path] = None
        return _CACHED[path]


def rerank(settings, query: str, candidates: list[dict], text_key: str = 'text',
           top_k: int | None = None) -> tuple[list[dict], bool]:
    """Reorder candidates by cross-encoder relevance. Returns (items, reranked)."""
    model = get_reranker(settings)
    if model is None or not candidates:
        return candidates, False
    pairs = [(query, str(candidate.get(text_key, ''))) for candidate in candidates]
    scores = model.predict(pairs)
    order = sorted(range(len(candidates)), key=lambda i: -float(scores[i]))
    reranked = [candidates[i] for i in order]
    if top_k:
        reranked = reranked[:top_k]
    return reranked, True
