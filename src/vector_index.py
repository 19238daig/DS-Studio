"""sqlite-vec backed vector store with a pluggable embedding function.

The default embedding is a deterministic hashed character/word n-gram vector:
it needs no external model, works offline and is stable for tests. When an
embeddings-capable model becomes available, swap `embed_text` for a provider
call — the store schema, hybrid scoring and call sites do not change.

Storage lives in one SQLite database under state/ with per-namespace
partitions (e.g. 'memory:analyst', 'kb'), so knowledge and agent memory share
one index file without seeing each other's rows.
"""
from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from pathlib import Path

import sqlite_vec

EMBED_DIM = 256
_WORD = re.compile(r'[a-zA-Z0-9\u4e00-\u9fff]+')

# Keep known stop-words out of the hashed grams; cheap and deterministic.
_STOP = {'的', '了', '和', '是', '在', 'the', 'a', 'an', 'of', 'to', 'is'}


def embed_text(text: str, dim: int = EMBED_DIM) -> list[float]:
    """Deterministic local embedding: hashed word + character trigram counts."""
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


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class VectorIndex:
    """Per-workspace vector store. One file, namespaced partitions."""

    def __init__(self, path: str | Path, dim: int = EMBED_DIM):
        self.dim = dim
        existed = Path(path).exists()
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.enable_load_extension(True)
        sqlite_vec.load(self.conn)
        self.conn.enable_load_extension(False)
        self.conn.execute(
            'CREATE TABLE IF NOT EXISTS documents ('
            'doc_id TEXT PRIMARY KEY, namespace TEXT NOT NULL, text TEXT NOT NULL, ref TEXT)'
        )
        self.conn.execute(
            f'CREATE VIRTUAL TABLE IF NOT EXISTS vec_items USING vec0('
            f'doc_id TEXT PRIMARY KEY, namespace TEXT, embedding float[{dim}])'
        )
        self.conn.commit()
        if not existed:
            self.conn.execute('PRAGMA journal_mode=WAL')

    def upsert(self, namespace: str, doc_id: str, text: str, ref: str = '') -> None:
        vector = embed_text(text, self.dim)
        with self.conn:
            self.conn.execute('DELETE FROM documents WHERE doc_id = ?', (doc_id,))
            self.conn.execute('DELETE FROM vec_items WHERE doc_id = ?', (doc_id,))
            self.conn.execute('INSERT INTO documents (doc_id, namespace, text, ref) VALUES (?,?,?,?)',
                              (doc_id, namespace, text, ref))
            self.conn.execute('INSERT INTO vec_items (doc_id, namespace, embedding) VALUES (?,?,?)',
                              (doc_id, namespace, pack_vector(vector)))

    def remove(self, namespace: str, doc_id: str) -> None:
        with self.conn:
            self.conn.execute('DELETE FROM documents WHERE doc_id = ?', (doc_id,))
            self.conn.execute('DELETE FROM vec_items WHERE doc_id = ?', (doc_id,))

    def search(self, namespace: str, query: str, k: int = 6) -> list[tuple[str, str, float]]:
        """Return [(doc_id, text, similarity)] sorted by descending similarity."""
        query_vector = pack_vector(embed_text(query, self.dim))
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
                similarity = 1.0 - distance * distance / 2.0  # L2 on unit vectors -> cosine
                hits.append((doc_id, row[0], similarity))
        return hits

    def close(self) -> None:
        self.conn.close()


def pack_vector(vector: list[float]) -> bytes:
    """sqlite-vec KNN queries accept compact little-endian float32 blobs."""
    import struct
    return b''.join(struct.pack('<f', v) for v in vector)
