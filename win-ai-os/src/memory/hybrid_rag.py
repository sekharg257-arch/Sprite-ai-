"""CPU-only hybrid RAG store combining FTS5 BM25, cosine vectors, and RRF (k=60)."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import struct
import threading
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from common.schemas import TaintLevel
from common.vault import SecretScrubber

DEFAULT_RRF_K = 60
_TOKEN_RE = re.compile(r"[a-z0-9_]+")

_RAG_DDL = """
CREATE TABLE IF NOT EXISTS rag_chunks (
    chunk_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL,
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    taint INTEGER NOT NULL,
    metadata_json TEXT NOT NULL,
    embedding_blob BLOB NOT NULL,
    embedding_dim INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rag_chunks_doc_id ON rag_chunks(doc_id);
CREATE INDEX IF NOT EXISTS idx_rag_chunks_taint ON rag_chunks(taint);

CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts USING fts5(
    text,
    source,
    content='rag_chunks',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS rag_chunks_ai AFTER INSERT ON rag_chunks BEGIN
    INSERT INTO rag_chunks_fts(rowid, text, source)
    VALUES (new.rowid, new.text, new.source);
END;

CREATE TRIGGER IF NOT EXISTS rag_chunks_ad AFTER DELETE ON rag_chunks BEGIN
    INSERT INTO rag_chunks_fts(rag_chunks_fts, rowid, text, source)
    VALUES ('delete', old.rowid, old.text, old.source);
END;

CREATE TRIGGER IF NOT EXISTS rag_chunks_au AFTER UPDATE ON rag_chunks BEGIN
    INSERT INTO rag_chunks_fts(rag_chunks_fts, rowid, text, source)
    VALUES ('delete', old.rowid, old.text, old.source);
    INSERT INTO rag_chunks_fts(rowid, text, source)
    VALUES (new.rowid, new.text, new.source);
END;
"""


def _normalize_iso(value: datetime | str | None) -> str:
    if value is None:
        return datetime.now(UTC).isoformat()
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _build_fts_query(query: str) -> str:
    tokens = _tokenize(query)
    if not tokens:
        return ""
    return " OR ".join(f'"{token}"' for token in tokens)


def _l2_normalize(vector: Sequence[float]) -> tuple[float, ...]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0.0:
        return tuple(0.0 for _ in vector)
    return tuple(v / norm for v in vector)


def _pack_vector(vector: Sequence[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def _unpack_vector(blob: bytes, dim: int) -> tuple[float, ...]:
    values: tuple[float, ...] = struct.unpack(f"<{dim}f", blob)
    return values


def _dot(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(vec_a, vec_b, strict=True))


class Embedder(Protocol):
    """Protocol for CPU-friendly text embedding implementations."""

    @property
    def dim(self) -> int:
        """Dimensionality of emitted embedding vectors."""

    def embed(self, text: str) -> tuple[float, ...]:
        """Return an embedding vector for text."""


class HashedBoWEmbedder:
    """Zero-dependency, deterministic CPU-only signed feature-hashing BoW embedder."""

    def __init__(self, dim: int = 128) -> None:
        if dim < 1:
            raise ValueError("dim must be >= 1")
        self._dim = dim

    @property
    def dim(self) -> int:
        """Embedding vector dimension."""
        return self._dim

    def embed(self, text: str) -> tuple[float, ...]:
        """Embed text into an L2-normalized deterministic float vector."""
        buckets = [0.0] * self._dim
        for token in _tokenize(text):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % self._dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            buckets[idx] += sign
        return _l2_normalize(buckets)


class RagChunk(BaseModel):
    """Immutable indexed chunk carrying provenance and monotonic taint."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: str
    doc_id: str
    text: str
    source: str
    taint: TaintLevel
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class RagHit(BaseModel):
    """Immutable hybrid retrieval hit propagating the source chunk's taint."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk: RagChunk
    rrf_score: float
    bm25_rank: int | None = None
    vector_rank: int | None = None
    vector_score: float = 0.0
    rerank_score: float | None = None
    taint: TaintLevel


class Reranker(Protocol):
    """Protocol for optional second-stage chunk rerankers."""

    def rerank(self, query: str, hits: Sequence[RagHit]) -> list[RagHit]:
        """Return hits ordered by reranked relevance while preserving taint."""


class TokenOverlapReranker:
    """CPU-only reranker scoring unique query-token coverage over chunk text."""

    def rerank(self, query: str, hits: Sequence[RagHit]) -> list[RagHit]:
        """Sort hits by query token overlap then RRF score without altering taint."""
        query_tokens = set(_tokenize(query))
        scored: list[RagHit] = []
        for hit in hits:
            if not query_tokens:
                overlap = 0.0
            else:
                doc_tokens = set(_tokenize(f"{hit.chunk.source} {hit.chunk.text}"))
                overlap = len(query_tokens & doc_tokens) / len(query_tokens)
            scored.append(hit.model_copy(update={"rerank_score": overlap}))
        scored.sort(
            key=lambda item: (item.rerank_score or 0.0, item.rrf_score),
            reverse=True,
        )
        return scored


def _row_to_chunk(row: sqlite3.Row) -> RagChunk:
    raw_meta = json.loads(str(row["metadata_json"]))
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    return RagChunk(
        chunk_id=str(row["chunk_id"]),
        doc_id=str(row["doc_id"]),
        text=str(row["text"]),
        source=str(row["source"]),
        taint=TaintLevel(int(row["taint"])),
        metadata=meta,
        created_at=str(row["created_at"]),
    )


def _compute_rrf_score(bm25_rank: int | None, vector_rank: int | None, rrf_k: int) -> float:
    score = 0.0
    if bm25_rank is not None:
        score += 1.0 / (rrf_k + bm25_rank)
    if vector_rank is not None:
        score += 1.0 / (rrf_k + vector_rank)
    return score


class HybridRagStore:
    """Hybrid SQLite FTS5 + normalized cosine vector store with RRF (k=60)."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
        scrubber: SecretScrubber | None = None,
        rrf_k: int = DEFAULT_RRF_K,
    ) -> None:
        if rrf_k < 1:
            raise ValueError("rrf_k must be >= 1")
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._embedder: Embedder = embedder if embedder is not None else HashedBoWEmbedder()
        self._reranker = reranker
        self._scrubber = scrubber if scrubber is not None else SecretScrubber()
        self._rrf_k = rrf_k
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=FULL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(_RAG_DDL)
            self._conn.commit()

    def _insert_chunk(self, chunk: RagChunk, meta_json: str, blob: bytes, dim: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO rag_chunks (
                    chunk_id, doc_id, text, source, taint,
                    metadata_json, embedding_blob, embedding_dim, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chunk.chunk_id,
                    chunk.doc_id,
                    chunk.text,
                    chunk.source,
                    int(chunk.taint),
                    meta_json,
                    blob,
                    dim,
                    chunk.created_at,
                ),
            )
            self._conn.commit()

    def add_chunk(
        self,
        doc_id: str,
        text: str,
        source: str,
        taint: TaintLevel = TaintLevel.UNTRUSTED_FILE,
        *,
        metadata: Mapping[str, Any] | None = None,
        chunk_id: str | None = None,
        created_at: datetime | str | None = None,
    ) -> RagChunk:
        """Scrub, embed, and index a chunk with its source taint label."""
        raw_meta = dict(metadata) if metadata is not None else {}
        clean_meta: dict[str, Any] = self._scrubber.scrub_obj(raw_meta)
        chunk = RagChunk(
            chunk_id=chunk_id if chunk_id is not None else uuid.uuid4().hex,
            doc_id=self._scrubber.scrub(doc_id),
            text=self._scrubber.scrub(text),
            source=self._scrubber.scrub(source),
            taint=taint,
            metadata=clean_meta,
            created_at=_normalize_iso(created_at),
        )
        meta_json = json.dumps(clean_meta, sort_keys=True, ensure_ascii=False)
        norm_vec = _l2_normalize(self._embedder.embed(f"{chunk.source} {chunk.text}"))
        self._insert_chunk(chunk, meta_json, _pack_vector(norm_vec), len(norm_vec))
        return chunk

    def _bm25_candidates(
        self,
        fts_query: str,
        candidate_k: int,
        max_taint: TaintLevel | None,
    ) -> tuple[dict[str, int], dict[str, RagChunk]]:
        if not fts_query:
            return {}, {}
        max_taint_val = None if max_taint is None else int(max_taint)
        sql = """
            SELECT c.chunk_id, c.doc_id, c.text, c.source, c.taint,
                   c.metadata_json, c.created_at, bm25(rag_chunks_fts) AS rank
            FROM rag_chunks_fts
            JOIN rag_chunks AS c ON c.rowid = rag_chunks_fts.rowid
            WHERE rag_chunks_fts MATCH ?
              AND (? IS NULL OR c.taint <= ?)
            ORDER BY rank ASC, c.chunk_id ASC
            LIMIT ?
        """
        params = (fts_query, max_taint_val, max_taint_val, candidate_k)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        ranks: dict[str, int] = {}
        chunks: dict[str, RagChunk] = {}
        for idx, row in enumerate(rows, start=1):
            chunk = _row_to_chunk(row)
            ranks[chunk.chunk_id] = idx
            chunks[chunk.chunk_id] = chunk
        return ranks, chunks

    def _vector_candidates(
        self,
        query_vec: tuple[float, ...],
        candidate_k: int,
        max_taint: TaintLevel | None,
    ) -> tuple[dict[str, int], dict[str, float], dict[str, RagChunk]]:
        if all(value == 0.0 for value in query_vec):
            return {}, {}, {}
        max_taint_val = None if max_taint is None else int(max_taint)
        sql = """
            SELECT chunk_id, doc_id, text, source, taint,
                   metadata_json, embedding_blob, embedding_dim, created_at
            FROM rag_chunks
            WHERE (? IS NULL OR taint <= ?)
        """
        with self._lock:
            rows = self._conn.execute(sql, (max_taint_val, max_taint_val)).fetchall()
        scored: list[tuple[float, str, RagChunk]] = []
        for row in rows:
            dim = int(row["embedding_dim"])
            if dim != len(query_vec):
                continue
            vec = _unpack_vector(bytes(row["embedding_blob"]), dim)
            sim = _dot(query_vec, vec)
            if sim > 0.0:
                chunk = _row_to_chunk(row)
                scored.append((sim, chunk.chunk_id, chunk))
        scored.sort(key=lambda item: (-item[0], item[1]))
        ranks: dict[str, int] = {}
        scores: dict[str, float] = {}
        chunks: dict[str, RagChunk] = {}
        for idx, (sim, cid, chunk) in enumerate(scored[:candidate_k], start=1):
            ranks[cid] = idx
            scores[cid] = sim
            chunks[cid] = chunk
        return ranks, scores, chunks

    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        candidate_k: int = 50,
        max_taint: TaintLevel | None = None,
        use_reranker: bool = True,
    ) -> list[RagHit]:
        """Run BM25 + cosine vector search fused with Reciprocal Rank Fusion (k=60)."""
        if limit < 1 or candidate_k < 1:
            raise ValueError("limit and candidate_k must be >= 1")
        clean_query = self._scrubber.scrub(query)
        fts_query = _build_fts_query(clean_query)
        query_vec = _l2_normalize(self._embedder.embed(clean_query))
        bm25_ranks, bm25_chunks = self._bm25_candidates(fts_query, candidate_k, max_taint)
        vec_ranks, vec_scores, vec_chunks = self._vector_candidates(
            query_vec, candidate_k, max_taint
        )
        all_chunks = {**bm25_chunks, **vec_chunks}
        hits = [
            RagHit(
                chunk=chunk,
                rrf_score=_compute_rrf_score(bm25_ranks.get(cid), vec_ranks.get(cid), self._rrf_k),
                bm25_rank=bm25_ranks.get(cid),
                vector_rank=vec_ranks.get(cid),
                vector_score=vec_scores.get(cid, 0.0),
                taint=chunk.taint,
            )
            for cid, chunk in all_chunks.items()
        ]
        hits.sort(key=lambda item: (-item.rrf_score, item.chunk.chunk_id))
        if use_reranker and self._reranker is not None:
            hits = self._reranker.rerank(clean_query, hits)
        return hits[:limit]

    def delete_chunk(self, chunk_id: str) -> bool:
        """Delete a chunk by ID; return True if a row was removed."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM rag_chunks WHERE chunk_id = ?", (chunk_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def count(self) -> int:
        """Return total number of indexed chunks."""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM rag_chunks").fetchone()
            return int(row[0])

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> HybridRagStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
