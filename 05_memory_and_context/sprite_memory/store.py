from __future__ import annotations

import hashlib
import re
import sqlite3
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sprite_core.policy import redact_secrets
from sprite_memory.port import MemoryPort

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _safe_fts_query(query: str) -> str:
    tokens = _TOKEN_RE.findall(query.lower())
    return " OR ".join(f'"{tok}"' for tok in tokens[:12])


class SessionBuffer:
    """L1 bounded token-budget ring buffer."""

    def __init__(self, max_tokens: int = 4000, max_turns: int = 16) -> None:
        self.max_tokens = max_tokens
        self._items: deque[dict[str, str]] = deque(maxlen=max_turns)

    def add(self, role: str, content: str) -> None:
        self._items.append({"role": role, "content": redact_secrets(content)})
        while self.token_count() > self.max_tokens and len(self._items) > 1:
            self._items.popleft()

    def token_count(self) -> int:
        return sum(max(1, len(item["content"]) // 4) for item in self._items)

    def messages(self) -> list[dict[str, str]]:
        return list(self._items)


class ThreeTierMemory(MemoryPort):
    """L1 SessionBuffer + L2 SQLite/FTS5 facts, KG edges & redacted audit log."""

    def __init__(self, db_path: str | Path = ":memory:", *, max_l1_tokens: int = 4000) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.l1 = SessionBuffer(max_tokens=max_l1_tokens)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self._conn.commit()

    def remember_fact(
        self,
        user_id: str,
        category: str,
        key: str,
        value: str,
        *,
        source: str = "user",
        source_trust: str = "user",
    ) -> dict[str, Any]:
        now = datetime.now(UTC).isoformat()
        safe_val = redact_secrets(value)
        fid = hashlib.sha256(f"{user_id}:{category}:{key}".encode()).hexdigest()[:16]
        self._conn.execute("DELETE FROM facts WHERE id = ?", (fid,))
        self._conn.execute(
            """
            INSERT INTO facts (id, user_id, category, key, value, confidence, source, source_trust, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1.0, ?, ?, ?, ?)
            """,
            (fid, user_id, category, key, safe_val, source, source_trust, now, now),
        )
        self._conn.commit()
        return {"id": fid, "user_id": user_id, "category": category, "key": key, "value": safe_val}

    def search_facts(self, query: str, *, user_id: str = "owner", limit: int = 5) -> list[dict[str, Any]]:
        fts_q = _safe_fts_query(query)
        if not fts_q:
            rows = self._conn.execute(
                "SELECT id, category, key, value, source_trust, updated_at FROM facts WHERE user_id = ? ORDER BY updated_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT f.id, f.category, f.key, f.value, f.source_trust, f.updated_at
                FROM facts_fts ft
                JOIN facts f ON f.rowid = ft.rowid
                WHERE facts_fts MATCH ? AND f.user_id = ?
                ORDER BY bm25(facts_fts)
                LIMIT ?
                """,
                (fts_q, user_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def forget_fact(self, user_id: str, category: str, key: str) -> bool:
        cur = self._conn.execute(
            "DELETE FROM facts WHERE user_id = ? AND category = ? AND key = ?",
            (user_id, category, key),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def add_kg_edge(self, subject: str, predicate: str, obj: str, *, source_doc: str = "") -> str:
        eid = uuid.uuid4().hex[:16]
        now = datetime.now(UTC).isoformat()
        self._conn.execute(
            "INSERT INTO kg_edges (id, subject, predicate, object, source_doc, weight, updated_at) VALUES (?, ?, ?, ?, ?, 1.0, ?)",
            (eid, subject, predicate, obj, source_doc, now),
        )
        self._conn.commit()
        return eid

    def query_kg(self, subject: str, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT subject, predicate, object, source_doc FROM kg_edges WHERE lower(subject) = lower(?) LIMIT ?",
            (subject, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def log_audit(
        self,
        tool_name: str,
        risk_tier: int,
        decision: str,
        *,
        proposal_id: str = "",
        args_sha256: str = "",
        result: str = "",
    ) -> str:
        aid = uuid.uuid4().hex[:16]
        now = datetime.now(UTC).isoformat()
        self._conn.execute(
            "INSERT INTO audit_log (id, proposal_id, tool_name, risk_tier, decision, args_sha256, redacted_result, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (aid, proposal_id, tool_name, risk_tier, decision, args_sha256, redact_secrets(result)[:500], now),
        )
        self._conn.commit()
        return aid

    def recent_audit(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, proposal_id, tool_name, risk_tier, decision, args_sha256, redacted_result, created_at FROM audit_log ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        self._conn.close()

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn
