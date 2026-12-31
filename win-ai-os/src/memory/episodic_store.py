"""SQLite WAL (synchronous=FULL) episodic memory store with FTS5 BM25 search."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType

from pydantic import BaseModel, ConfigDict

from common.schemas import TaintLevel
from common.vault import SecretScrubber

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")

_EPISODIC_DDL = """
CREATE TABLE IF NOT EXISTS episodes (
    episode_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    summary TEXT NOT NULL,
    tags TEXT NOT NULL,
    taint INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_episodes_created_at ON episodes(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_episodes_run_id ON episodes(run_id);

CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
    actor,
    action,
    outcome,
    summary,
    tags,
    content='episodes',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS episodes_ai AFTER INSERT ON episodes BEGIN
    INSERT INTO episodes_fts(rowid, actor, action, outcome, summary, tags)
    VALUES (new.rowid, new.actor, new.action, new.outcome, new.summary, new.tags);
END;

CREATE TRIGGER IF NOT EXISTS episodes_ad AFTER DELETE ON episodes BEGIN
    INSERT INTO episodes_fts(episodes_fts, rowid, actor, action, outcome, summary, tags)
    VALUES ('delete', old.rowid, old.actor, old.action, old.outcome, old.summary, old.tags);
END;

CREATE TRIGGER IF NOT EXISTS episodes_au AFTER UPDATE ON episodes BEGIN
    INSERT INTO episodes_fts(episodes_fts, rowid, actor, action, outcome, summary, tags)
    VALUES ('delete', old.rowid, old.actor, old.action, old.outcome, old.summary, old.tags);
    INSERT INTO episodes_fts(rowid, actor, action, outcome, summary, tags)
    VALUES (new.rowid, new.actor, new.action, new.outcome, new.summary, new.tags);
END;
"""


def _normalize_iso(value: datetime | str | None) -> str:
    if value is None:
        return datetime.now(UTC).isoformat()
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def _build_fts_query(query: str) -> str:
    tokens = _TOKEN_RE.findall(query)
    if not tokens:
        return ""
    return " ".join(f'"{token}"' for token in tokens)


class EpisodeRecord(BaseModel):
    """Immutable episodic memory entry returned from EpisodicStore."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    episode_id: str
    run_id: str
    actor: str
    action: str
    outcome: str
    summary: str
    tags: tuple[str, ...]
    taint: TaintLevel
    created_at: str
    score: float | None = None


def _row_to_episode(row: sqlite3.Row, *, score: float | None = None) -> EpisodeRecord:
    raw_tags = json.loads(str(row["tags"]))
    tags = tuple(str(item) for item in raw_tags) if isinstance(raw_tags, list) else ()
    return EpisodeRecord(
        episode_id=str(row["episode_id"]),
        run_id=str(row["run_id"]),
        actor=str(row["actor"]),
        action=str(row["action"]),
        outcome=str(row["outcome"]),
        summary=str(row["summary"]),
        tags=tags,
        taint=TaintLevel(int(row["taint"])),
        created_at=str(row["created_at"]),
        score=score,
    )


class EpisodicStore:
    """Thread-safe episodic memory backed by SQLite WAL(FULL) and FTS5 BM25."""

    def __init__(self, db_path: Path | str, scrubber: SecretScrubber | None = None) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._scrubber = scrubber if scrubber is not None else SecretScrubber()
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
            self._conn.executescript(_EPISODIC_DDL)
            self._conn.commit()

    def _insert_episode(self, record: EpisodeRecord, tags_json: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO episodes (
                    episode_id, run_id, actor, action, outcome,
                    summary, tags, taint, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.episode_id,
                    record.run_id,
                    record.actor,
                    record.action,
                    record.outcome,
                    record.summary,
                    tags_json,
                    int(record.taint),
                    record.created_at,
                ),
            )
            self._conn.commit()

    def record(
        self,
        run_id: str,
        actor: str,
        action: str,
        outcome: str,
        summary: str,
        tags: Sequence[str] = (),
        taint: TaintLevel = TaintLevel.INTERNAL_MEMORY,
        *,
        episode_id: str | None = None,
        created_at: datetime | str | None = None,
    ) -> EpisodeRecord:
        """Scrub and persist an episode record synchronously."""
        clean_tags = tuple(self._scrubber.scrub(tag) for tag in tags)
        record = EpisodeRecord(
            episode_id=episode_id if episode_id is not None else uuid.uuid4().hex,
            run_id=self._scrubber.scrub(run_id),
            actor=self._scrubber.scrub(actor),
            action=self._scrubber.scrub(action),
            outcome=self._scrubber.scrub(outcome),
            summary=self._scrubber.scrub(summary),
            tags=clean_tags,
            taint=taint,
            created_at=_normalize_iso(created_at),
        )
        self._insert_episode(record, json.dumps(list(clean_tags), ensure_ascii=False))
        return record

    def _search_fts(
        self,
        fts_query: str,
        since_norm: str | None,
        until_norm: str | None,
        limit: int,
    ) -> list[EpisodeRecord]:
        sql = """
            SELECT e.episode_id, e.run_id, e.actor, e.action, e.outcome,
                   e.summary, e.tags, e.taint, e.created_at,
                   bm25(episodes_fts) AS rank
            FROM episodes_fts
            JOIN episodes AS e ON e.rowid = episodes_fts.rowid
            WHERE episodes_fts MATCH ?
              AND (? IS NULL OR e.created_at >= ?)
              AND (? IS NULL OR e.created_at <= ?)
            ORDER BY rank ASC, e.created_at DESC
            LIMIT ?
        """
        params = (fts_query, since_norm, since_norm, until_norm, until_norm, limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_episode(row, score=-float(row["rank"])) for row in rows]

    def _search_window(
        self,
        since_norm: str | None,
        until_norm: str | None,
        limit: int,
    ) -> list[EpisodeRecord]:
        sql = """
            SELECT episode_id, run_id, actor, action, outcome,
                   summary, tags, taint, created_at
            FROM episodes
            WHERE (? IS NULL OR created_at >= ?)
              AND (? IS NULL OR created_at <= ?)
            ORDER BY created_at DESC
            LIMIT ?
        """
        params = (since_norm, since_norm, until_norm, until_norm, limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_episode(row) for row in rows]

    def search(
        self,
        query: str = "",
        *,
        since_iso: str | None = None,
        until_iso: str | None = None,
        limit: int = 20,
    ) -> list[EpisodeRecord]:
        """Search episodes by FTS5 BM25 query and optional inclusive UTC date window."""
        if limit < 1:
            raise ValueError("limit must be >= 1")
        since_norm = None if since_iso is None else _normalize_iso(since_iso)
        until_norm = None if until_iso is None else _normalize_iso(until_iso)
        fts_query = _build_fts_query(query)
        if fts_query:
            return self._search_fts(fts_query, since_norm, until_norm, limit)
        return self._search_window(since_norm, until_norm, limit)

    def recent(self, limit: int = 20) -> list[EpisodeRecord]:
        """Return the most recent episodes in reverse chronological order."""
        if limit < 1:
            raise ValueError("limit must be >= 1")
        return self._search_window(None, None, limit)

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> EpisodicStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
