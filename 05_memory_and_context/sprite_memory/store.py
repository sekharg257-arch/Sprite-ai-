from __future__ import annotations

import hashlib
import re
import sqlite3
import uuid
from collections import deque
from datetime import UTC, datetime, timedelta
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

    def _resolve_timestamp(self, created_at: str | None) -> str:
        return created_at.strip() if created_at and created_at.strip() else datetime.now(UTC).isoformat()

    def _date_clauses(
        self,
        alias: str,
        user_id: str,
        since_iso: str | None,
        until_iso: str | None,
    ) -> tuple[list[str], list[Any]]:
        clauses = [f"{alias}user_id = ?"]
        params: list[Any] = [user_id]
        if since_iso:
            clauses.append(f"{alias}created_at >= ?")
            params.append(since_iso)
        if until_iso:
            clauses.append(f"{alias}created_at < ?")
            params.append(until_iso)
        return clauses, params

    def record_decision(
        self,
        user_id: str,
        topic: str,
        decision: str,
        rationale: str = "",
        tags: str = "",
        source: str = "user",
        created_at: str | None = None,
    ) -> dict[str, Any]:
        did = uuid.uuid4().hex[:16]
        ts = self._resolve_timestamp(created_at)
        s_topic = redact_secrets(topic.strip())
        s_dec = redact_secrets(decision.strip())
        s_rat = redact_secrets(rationale.strip())
        s_tags = redact_secrets(tags.strip())
        s_src = redact_secrets(source.strip() or "user")
        self._conn.execute(
            """
            INSERT INTO decisions (id, user_id, topic, decision, rationale, tags, source, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (did, user_id, s_topic, s_dec, s_rat, s_tags, s_src, ts),
        )
        self._conn.commit()
        return {
            "id": did,
            "user_id": user_id,
            "topic": s_topic,
            "decision": s_dec,
            "rationale": s_rat,
            "tags": s_tags,
            "source": s_src,
            "created_at": ts,
        }

    def search_decisions(
        self,
        query: str = "",
        user_id: str = "owner",
        since_iso: str | None = None,
        until_iso: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        fts_q = _safe_fts_query(query)
        safe_limit = max(1, min(200, int(limit)))
        if not fts_q:
            clauses, params = self._date_clauses("", user_id, since_iso, until_iso)
            where = " AND ".join(clauses)
            rows = self._conn.execute(
                f"SELECT id, user_id, topic, decision, rationale, tags, source, created_at "  # noqa: S608
                f"FROM decisions WHERE {where} ORDER BY created_at DESC LIMIT ?",
                (*params, safe_limit),
            ).fetchall()
        else:
            clauses, params = self._date_clauses("d.", user_id, since_iso, until_iso)
            where = " AND ".join(clauses)
            rows = self._conn.execute(
                f"SELECT d.id, d.user_id, d.topic, d.decision, d.rationale, d.tags, d.source, d.created_at "  # noqa: S608
                f"FROM decisions_fts ft JOIN decisions d ON d.rowid = ft.rowid "
                f"WHERE decisions_fts MATCH ? AND {where} "
                f"ORDER BY bm25(decisions_fts), d.created_at DESC LIMIT ?",
                (fts_q, *params, safe_limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def record_episode(
        self,
        user_id: str,
        bot_name: str,
        summary: str,
        tags: str = "",
        created_at: str | None = None,
    ) -> dict[str, Any]:
        eid = uuid.uuid4().hex[:16]
        ts = self._resolve_timestamp(created_at)
        s_bot = redact_secrets(bot_name.strip())
        s_sum = redact_secrets(summary.strip())
        s_tags = redact_secrets(tags.strip())
        self._conn.execute(
            """
            INSERT INTO episodes (id, user_id, bot_name, summary, tags, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (eid, user_id, s_bot, s_sum, s_tags, ts),
        )
        self._conn.commit()
        return {
            "id": eid,
            "user_id": user_id,
            "bot_name": s_bot,
            "summary": s_sum,
            "tags": s_tags,
            "created_at": ts,
        }

    def search_episodes(
        self,
        query: str = "",
        user_id: str = "owner",
        since_iso: str | None = None,
        until_iso: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        fts_q = _safe_fts_query(query)
        safe_limit = max(1, min(200, int(limit)))
        if not fts_q:
            clauses, params = self._date_clauses("", user_id, since_iso, until_iso)
            where = " AND ".join(clauses)
            rows = self._conn.execute(
                f"SELECT id, user_id, bot_name, summary, tags, created_at "  # noqa: S608
                f"FROM episodes WHERE {where} ORDER BY created_at DESC LIMIT ?",
                (*params, safe_limit),
            ).fetchall()
        else:
            clauses, params = self._date_clauses("e.", user_id, since_iso, until_iso)
            where = " AND ".join(clauses)
            rows = self._conn.execute(
                f"SELECT e.id, e.user_id, e.bot_name, e.summary, e.tags, e.created_at "  # noqa: S608
                f"FROM episodes_fts ft JOIN episodes e ON e.rowid = ft.rowid "
                f"WHERE episodes_fts MATCH ? AND {where} "
                f"ORDER BY bm25(episodes_fts), e.created_at DESC LIMIT ?",
                (fts_q, *params, safe_limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def timeline(self, days: int = 7, user_id: str = "owner", limit: int = 30) -> list[dict[str, Any]]:
        window_days = max(1, min(365, int(days)))
        safe_limit = max(1, min(200, int(limit)))
        since_iso = (datetime.now(UTC) - timedelta(days=window_days)).isoformat()
        items: list[dict[str, Any]] = []
        for d in self.search_decisions(user_id=user_id, since_iso=since_iso, limit=safe_limit):
            items.append(
                {
                    "kind": "decision",
                    "id": d["id"],
                    "title": d["topic"],
                    "summary": d["decision"],
                    "tags": d["tags"],
                    "created_at": d["created_at"],
                }
            )
        for ep in self.search_episodes(user_id=user_id, since_iso=since_iso, limit=safe_limit):
            items.append(
                {
                    "kind": "episode",
                    "id": ep["id"],
                    "title": ep["bot_name"],
                    "summary": ep["summary"],
                    "tags": ep["tags"],
                    "created_at": ep["created_at"],
                }
            )
        fact_rows = self._conn.execute(
            "SELECT id, category, key, value, updated_at FROM facts WHERE user_id = ? AND updated_at >= ? ORDER BY updated_at DESC LIMIT ?",
            (user_id, since_iso, safe_limit),
        ).fetchall()
        for f in fact_rows:
            items.append(
                {
                    "kind": "fact",
                    "id": f["id"],
                    "title": f"{f['category']}:{f['key']}",
                    "summary": f["value"],
                    "tags": f["category"],
                    "created_at": f["updated_at"],
                }
            )
        items.sort(key=lambda row: str(row.get("created_at", "")), reverse=True)
        return items[:safe_limit]

    def close(self) -> None:
        self._conn.close()

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn
