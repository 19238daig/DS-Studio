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


_OLLAMA_PROBE_CACHE: dict[str, tuple[float, bool]] = {}


def _ollama_reachable(ollama_url: str) -> bool:
    global _OLLAMA_PROBE_CACHE
    now = time.monotonic()
    cached = _OLLAMA_PROBE_CACHE.get(ollama_url)
    if cached and now - cached[0] < 30:
        return cached[1]
    try:
        req = urlrequest.Request(ollama_url.rstrip('/') + '/api/version')
        with urlrequest.urlopen(req, timeout=1.5):
            reachable = True
    except Exception:
        reachable = False
    _OLLAMA_PROBE_CACHE[ollama_url] = (now, reachable)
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
        self.conn.execute('CREATE TABLE IF NOT EXISTS embedding_cache '
                          '(tag TEXT, hash TEXT, vector BLOB NOT NULL, PRIMARY KEY(tag, hash))')
        self.conn.commit()
        schema = self.conn.execute("SELECT value FROM index_meta WHERE key='schema'").fetchone()
        if schema != ('2',):
            # Derived cache only: original KB and role memory stay untouched.
            self.conn.execute('DROP TABLE IF EXISTS vec_items')
            self.conn.execute('DELETE FROM documents')
            self.conn.execute("DELETE FROM index_meta WHERE key='embedder'")
            self.conn.execute("INSERT OR REPLACE INTO index_meta VALUES ('schema','2')")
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
        doc_id = self._key(namespace, doc_id)
        if self.conn.execute('SELECT 1 FROM documents WHERE doc_id=? AND text=? AND ref=?',
                             (doc_id, text, ref)).fetchone():
            return
        vector = self._embedding(text)
        with self.conn:
            self.conn.execute('DELETE FROM documents WHERE doc_id = ?', (doc_id,))
            self.conn.execute('DELETE FROM vec_items WHERE doc_id = ?', (doc_id,))
            self.conn.execute('INSERT INTO documents (doc_id, namespace, text, ref) VALUES (?,?,?,?)',
                              (doc_id, namespace, text, ref))
            self.conn.execute('INSERT INTO vec_items (doc_id, namespace, embedding) VALUES (?,?,?)',
                              (doc_id, namespace, vector))

    def remove(self, namespace: str, doc_id: str) -> None:
        doc_id = self._key(namespace, doc_id)
        with self.conn:
            self.conn.execute('DELETE FROM documents WHERE doc_id = ?', (doc_id,))
            self.conn.execute('DELETE FROM vec_items WHERE doc_id = ?', (doc_id,))

    def search(self, namespace: str, query: str, k: int = 6, allowed_ids: list[str] | None = None) -> list[tuple[str, str, float]]:
        """Return [(doc_id, text, cosine)] sorted by descending similarity."""
        if allowed_ids is not None and not allowed_ids:
            return []
        if allowed_ids is None and not self.conn.execute(
                'SELECT 1 FROM documents WHERE namespace=? LIMIT 1', (namespace,)).fetchone():
            return []
        query_vector = self._embedding(query)
        if allowed_ids is not None:
            if not allowed_ids:
                return []
            keys = [self._key(namespace, key) for key in dict.fromkeys(allowed_ids)]
            marks = ','.join('?' for _ in keys)
            # Filter BEFORE ranking; revoked/private documents cannot consume
            # the top-k or enter the candidate pool. Exact scan is bounded by
            # the small authorized KB, independent of other namespaces.
            rows = self.conn.execute(
                'SELECT doc_id,vec_distance_cosine(embedding,?) AS distance FROM vec_items '
                f'WHERE namespace=? AND doc_id IN ({marks}) ORDER BY distance,doc_id LIMIT ?',
                (query_vector, namespace, *keys, k)).fetchall()
            return [(self._external_id(namespace, key), self.conn.execute(
                'SELECT text FROM documents WHERE doc_id=?', (key,)).fetchone()[0], 1-float(distance))
                for key, distance in rows]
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
                hits.append((self._external_id(namespace, doc_id), row[0], 1.0 - distance * distance / 2.0))
        return hits

    @staticmethod
    def _key(namespace, doc_id):
        return json.dumps([namespace, doc_id], separators=(',', ':'), ensure_ascii=True)

    @staticmethod
    def _external_id(namespace, key):
        try:
            stored_namespace, doc_id = json.loads(key)
            return doc_id if stored_namespace == namespace else key
        except (ValueError, TypeError):
            return key

    def ids(self, namespace):
        return {self._external_id(namespace, row[0]) for row in self.conn.execute(
            'SELECT doc_id FROM documents WHERE namespace=?', (namespace,))}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self) -> None:
        self.conn.close()

    def _embedding(self, text):
        digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
        cached = self.conn.execute('SELECT vector FROM embedding_cache WHERE tag=? AND hash=?',
                                   (self.tag, digest)).fetchone()
        if cached:
            return cached[0]
        values = self.embed_fn(text)
        if len(values) != self.dim or any(not math.isfinite(v) for v in values):
            raise ValueError('Embedding backend returned an invalid dimension or non-finite vector')
        vector = pack_vector(values)
        with self.conn:
            self.conn.execute('INSERT OR REPLACE INTO embedding_cache VALUES (?,?,?)', (self.tag, digest, vector))
        return vector
