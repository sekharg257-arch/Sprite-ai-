from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sprite_core.policy import redact_secrets
from sprite_memory.store import ThreeTierMemory

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_DIM = 64


def embed_text_local(text: str, dim: int = _DIM) -> list[float]:
    """Deterministic zero-dependency CPU bag-of-hashes embedding (no GPU VRAM used)."""
    vec = [0.0] * dim
    for tok in _TOKEN_RE.findall(text.lower()):
        idx = int(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).hexdigest(), 16) % dim
        vec[idx] += 1.0
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec] if norm > 0 else vec


def cosine_similarity(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


def chunk_document(text: str, *, chunk_size: int = 400, overlap: int = 60) -> list[str]:
    clean = " ".join(text.split())
    if not clean:
        return []
    chunks: list[str] = []
    start = 0
    step = max(1, chunk_size - overlap)
    while start < len(clean):
        chunks.append(clean[start : start + chunk_size])
        start += step
    return chunks


class DocRAG:
    """Friday-inspired local document RAG tagging every retrieved chunk untrusted_doc."""

    def __init__(self, memory: ThreeTierMemory) -> None:
        self.memory = memory

    def index_text(self, source_doc: str, text: str) -> int:
        chunks = chunk_document(redact_secrets(text))
        now = datetime.now(UTC).isoformat()
        for idx, ch in enumerate(chunks):
            cid = uuid.uuid4().hex[:16]
            vec_json = json.dumps(embed_text_local(ch))
            self.memory.conn.execute(
                """
                INSERT INTO doc_chunks (id, source_doc, chunk_index, text, source_trust, vector_json, created_at)
                VALUES (?, ?, ?, ?, 'untrusted_doc', ?, ?)
                """,
                (cid, source_doc, idx, ch, vec_json, now),
            )
        self.memory.conn.commit()
        return len(chunks)

    def retrieve(self, query: str, *, top_k: int = 3) -> list[dict[str, Any]]:
        tokens = _TOKEN_RE.findall(query.lower())
        q_vec = embed_text_local(query)
        rows = self.memory.conn.execute(
            "SELECT id, source_doc, chunk_index, text, source_trust, vector_json FROM doc_chunks"
        ).fetchall()
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            txt_low = str(r["text"]).lower()
            lex = sum(1.0 for t in tokens if t in txt_low) / max(1, len(tokens))
            vec = json.loads(r["vector_json"]) if r["vector_json"] else []
            dense = cosine_similarity(q_vec, vec)
            score = 0.45 * lex + 0.55 * dense
            if score > 0.0:
                scored.append(
                    (
                        round(score, 4),
                        {
                            "id": r["id"],
                            "source_doc": r["source_doc"],
                            "chunk_index": r["chunk_index"],
                            "text": r["text"],
                            "source_trust": r["source_trust"],
                            "score": round(score, 4),
                        },
                    )
                )
        scored.sort(key=lambda item: item[0], reverse=True)
        return [item[1] for item in scored[:top_k]]
