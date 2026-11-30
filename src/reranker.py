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
    cache_key=path+':'+getattr(settings,'reranker_dtype','float16')
    with _LOCK:
        if cache_key not in _CACHED:
            try:
                from sentence_transformers import CrossEncoder
                import torch
                _CACHED[cache_key] = CrossEncoder(path, max_length=512, device='cpu',
                    model_kwargs={'torch_dtype':getattr(torch,getattr(settings,'reranker_dtype','float16'))})
            except Exception as exc:
                import logging
                logging.getLogger(__name__).warning('Reranker load unavailable: %s',type(exc).__name__)
                _CACHED[cache_key] = None
        return _CACHED[cache_key]


def rerank(settings, query: str, candidates: list[dict], text_key: str = 'text',
           top_k: int | None = None) -> tuple[list[dict], bool]:
    """Reorder candidates by cross-encoder relevance. Returns (items, reranked)."""
    model = get_reranker(settings)
    if model is None or not candidates:
        return candidates, False
    pairs = [(query, str(candidate.get(text_key, ''))) for candidate in candidates]
    try:
        # Bound CPU/GPU activation memory; the candidate list may contain long
        # multilingual chunks. Failed inference preserves the hybrid ordering.
        scores = model.predict(pairs, batch_size=1, show_progress_bar=False)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning('Reranker inference unavailable: %s', type(exc).__name__)
        return candidates[:top_k] if top_k else candidates, False
    order = sorted(range(len(candidates)), key=lambda i: -float(scores[i]))
    reranked = [candidates[i] for i in order]
    if top_k:
        reranked = reranked[:top_k]
    return reranked, True
