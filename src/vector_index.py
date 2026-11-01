"""sqlite-vec backed vector store with a pluggable embedding backend.

Embedder selection (build_embedder):
- 'ollama' - POST /api/embeddings to a local Ollama server (bge-m3 is the
  default model; excellent Chinese/English semantic quality, 1024 dims).
- 'local'  - deterministic hashed n-gram vectors; no external dependency,
  stable for tests. Fallback when Ollama is unreachable or explicitly chosen.

Each index stores the embedder tag it was built with; a tag or dimension
mismatch drops the stored vectors so callers re-embed on their next sync -
mixing vectors from different embedding spaces is never allowed.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
from pathlib import Path
from urllib import request as urlrequest

import sqlite_vec

EMBED_DIM = 256
OLLAMA_TIMEOUT = 60
_WORD = re.compile(r'[a-zA-Z0-9\u4e00-\u9fff]+')
_STOP = {'的', '了', '和', '是', '在', 'the', 'a', 'an', 'of', 'to', 'is'}


def _local_embed(text: str, dim: int = EMBED_DIM) -> list[float]:
    """Deterministic hashed word/trigram embedding (offline fallback)."""
    text = (text or '').casefold()
    vec = [0.0] * dim
    tokens = [w for w in _WORD.findall(text) if w not in _STOP]
    grams: list[str] = []
    for token in tokens:
        grams.append(token)
        if len(token) > 3:
            grams.extend(token[i:i + 3] for i in range(len(token) - 2))
    for gram in grams:
        digest = hashlib.md5(gram.encode('utf-8')).digest()
        index = int.from_bytes(digest[:4], 'little') % dim
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[index] += sign
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _ollama_embed(ollama_url: str, model: str, text: str) -> list[float]:
    req = urlrequest.Request(ollama_url.rstrip('/') + '/api/embeddings',
                             data=json.dumps({'model': model, 'prompt': text}).encode(),
                             headers={'Content-Type': 'application/json'})
    with urlrequest.urlopen(req, timeout=60) as response:
        vector = json.loads(response.read())['embedding']
    # Ollama returns raw (unnormalized) embeddings; L2-normalize so vec0's
    # distance metric behaves as cosine and scores stay in a sane range.
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


_OLLAMA_PROBE_CACHE: tuple[float, bool] | None = None


def _ollama_reachable(ollama_url: str) -> bool:
    global _OLLAMA_PROBE_CACHE
    now = time.monotonic()
    if _OLLAMA_PROBE_CACHE and now - _OLLAMA_PROBE_CACHE[0] < 30:
        return _OLLAMA_PROBE_CACHE[1]
    try:
        req = urlrequest.Request(ollama_url.rstrip('/') + '/api/version')
        with urlrequest.urlopen(req, timeout=1.5):
            reachable = True
    except Exception:
        reachable = False
    _OLLAMA_PROBE_CACHE = (now, reachable)
    return reachable


def build_embedder(settings=None) -> tuple[str, int, object]:
    """Return (tag, dim, embed_fn). 'auto' prefers local Ollama when reachable.

    settings=None (tests) always resolves to the deterministic local fallback."""
    if settings is None:
        return ('local-ngram', EMBED_DIM, _local_embed)
    backend = getattr(settings, 'embedding_backend', 'auto')
    ollama_url = getattr(settings, 'ollama_url', 'http://localhost:11434')
    model = getattr(settings, 'ollama_embed_model', 'bge-m3:latest')
    if backend in ('auto', 'ollama') and _ollama_reachable(ollama_url):
        return (f'ollama:{model}', 1024, lambda text: _ollama_embed(ollama_url, model, text))
    return ('local-ngram', EMBED_DIM, _local_embed)


def pack_vector(vector: list[float]) -> bytes:
    """sqlite-vec KNN queries accept compact little-endian float32 blobs."""
    import struct
    return b''.join(struct.pack('<f', v) for v in vector)


class VectorIndex:
    """Per-workspace vector store. One file, namespaced partitions."""

    def __init__(self, path: str | Path, embedder: tuple[str, int, object] | None = None,
                 dim: int = EMBED_DIM):
        self.tag, self.dim, self.embed_fn = (embedder if embedder else ('local-ngram', EMBED_DIM, _local_embed))
        existed = Path(path).exists()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.enable_load_extension(True)
        sqlite_vec.load(self.conn)
        self.conn.enable_load_extension(False)
        self.conn.execute(
            'CREATE TABLE IF NOT EXISTS documents ('
            'doc_id TEXT PRIMARY KEY, namespace TEXT NOT NULL, text TEXT NOT NULL, ref TEXT)')
        self.conn.execute(
            'CREATE TABLE IF NOT EXISTS index_meta (key TEXT PRIMARY KEY, value TEXT)')
        self.conn.commit()
        stored_tag = self.conn.execute(
            "SELECT value FROM index_meta WHERE key = 'embedder'").fetchone()
        if not existed or (stored_tag and stored_tag[0] != self.tag):
            # Different embedding space: stored vectors are meaningless here.
            self.conn.execute('DROP TABLE IF EXISTS vec_items')
            self.conn.execute('DELETE FROM documents')
            self.conn.execute(
                f'CREATE VIRTUAL TABLE IF NOT EXISTS vec_items USING vec0('
                f'doc_id TEXT PRIMARY KEY, namespace TEXT, embedding float[{self.dim}])')
            self.conn.execute(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('embedder', ?)", (self.tag,))
            self.conn.commit()
        elif not stored_tag:
            self.conn.execute(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('embedder', ?)", (self.tag,))
            self.conn.execute(
                f'CREATE VIRTUAL TABLE IF NOT EXISTS vec_items USING vec0('
                f'doc_id TEXT PRIMARY KEY, namespace TEXT, embedding float[{self.dim}])')
            self.conn.commit()

    def upsert(self, namespace: str, doc_id: str, text: str, ref: str = '') -> None:
        vector = pack_vector(self.embed_fn(text))
        with self.conn:
            self.conn.execute('DELETE FROM documents WHERE doc_id = ?', (doc_id,))
            self.conn.execute('DELETE FROM vec_items WHERE doc_id = ?', (doc_id,))
            self.conn.execute('INSERT INTO documents (doc_id, namespace, text, ref) VALUES (?,?,?,?)',
                              (doc_id, namespace, text, ref))
            self.conn.execute('INSERT INTO vec_items (doc_id, namespace, embedding) VALUES (?,?,?)',
                              (doc_id, namespace, vector))

    def remove(self, namespace: str, doc_id: str) -> None:
        with self.conn:
            self.conn.execute('DELETE FROM documents WHERE doc_id = ?', (doc_id,))
            self.conn.execute('DELETE FROM vec_items WHERE doc_id = ?', (doc_id,))

    def search(self, namespace: str, query: str, k: int = 6) -> list[tuple[str, str, float]]:
        """Return [(doc_id, text, cosine)] sorted by descending similarity."""
        query_vector = pack_vector(self.embed_fn(query))
        rows = self.conn.execute(
            'SELECT doc_id, distance FROM vec_items '
            'WHERE namespace = ? AND embedding MATCH ? AND k = ? ORDER BY distance',
            (namespace, query_vector, k),
        ).fetchall()
        hits = []
        for doc_id, distance in rows:
            row = self.conn.execute('SELECT text FROM documents WHERE doc_id = ?', (doc_id,)).fetchone()
            if row:
                distance = float(distance)
                hits.append((doc_id, row[0], 1.0 - distance * distance / 2.0))
        return hits

    def close(self) -> None:
        self.conn.close()
