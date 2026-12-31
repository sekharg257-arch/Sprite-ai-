"""Bi-temporal SQLite WAL (synchronous=FULL) knowledge graph."""

from __future__ import annotations

import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType

from pydantic import BaseModel, ConfigDict, Field

from common.schemas import TaintLevel
from common.vault import SecretScrubber

COMMITMENT_PREDICATES: frozenset[str] = frozenset(
    {"commitment", "committed_to", "promised", "deadline", "todo", "owes"}
)

_KG_DDL = """
CREATE TABLE IF NOT EXISTS entities (
    entity_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    display_name TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kg_facts (
    fact_id TEXT PRIMARY KEY,
    subject TEXT NOT NULL REFERENCES entities(entity_id),
    predicate TEXT NOT NULL,
    object TEXT NOT NULL,
    confidence REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    source_taint INTEGER NOT NULL,
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    recorded_from TEXT NOT NULL,
    recorded_to TEXT
);
CREATE INDEX IF NOT EXISTS idx_kg_facts_sp ON kg_facts(subject, predicate);
CREATE INDEX IF NOT EXISTS idx_kg_facts_valid ON kg_facts(valid_from, valid_to);
CREATE INDEX IF NOT EXISTS idx_kg_facts_recorded ON kg_facts(recorded_from, recorded_to);
"""


def _normalize_iso(value: datetime | str | None) -> str:
    if value is None:
        return datetime.now(UTC).isoformat()
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def _advance_if_tied(ts_iso: str, prior_iso: str) -> str:
    if ts_iso > prior_iso:
        return ts_iso
    prior_dt = datetime.fromisoformat(prior_iso)
    return (prior_dt + timedelta(microseconds=1)).astimezone(UTC).isoformat()


def _intervals_overlap(
    start_a: str,
    end_a: str | None,
    start_b: str,
    end_b: str | None,
) -> bool:
    before_a_ends = end_a is None or start_b < end_a
    before_b_ends = end_b is None or start_a < end_b
    return before_a_ends and before_b_ends


class KgEntity(BaseModel):
    """Immutable entity node stored in the bi-temporal knowledge graph."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entity_id: str
    entity_type: str
    display_name: str
    created_at: str


class KgFact(BaseModel):
    """Immutable bi-temporal fact version (`valid` x `recorded` intervals)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fact_id: str
    subject: str
    predicate: str
    object: str
    confidence: float = Field(ge=0.0, le=1.0)
    source_taint: TaintLevel
    valid_from: str
    valid_to: str | None = None
    recorded_from: str
    recorded_to: str | None = None


def _row_to_fact(row: sqlite3.Row) -> KgFact:
    raw_valid_to = row["valid_to"]
    raw_rec_to = row["recorded_to"]
    return KgFact(
        fact_id=str(row["fact_id"]),
        subject=str(row["subject"]),
        predicate=str(row["predicate"]),
        object=str(row["object"]),
        confidence=float(row["confidence"]),
        source_taint=TaintLevel(int(row["source_taint"])),
        valid_from=str(row["valid_from"]),
        valid_to=None if raw_valid_to is None else str(raw_valid_to),
        recorded_from=str(row["recorded_from"]),
        recorded_to=None if raw_rec_to is None else str(raw_rec_to),
    )


class TemporalKnowledgeGraph:
    """Append-versioning bi-temporal KG preserving full valid and record history."""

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
            self._conn.executescript(_KG_DDL)
            self._conn.commit()

    def upsert_entity(
        self,
        entity_id: str,
        *,
        entity_type: str = "entity",
        display_name: str | None = None,
        created_at: datetime | str | None = None,
    ) -> KgEntity:
        """Insert or update an entity node with scrubbed text fields."""
        clean_id = self._scrubber.scrub(entity_id)
        clean_type = self._scrubber.scrub(entity_type)
        clean_name = self._scrubber.scrub(display_name if display_name is not None else entity_id)
        ts = _normalize_iso(created_at)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO entities (entity_id, entity_type, display_name, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(entity_id) DO UPDATE SET
                    entity_type = excluded.entity_type,
                    display_name = excluded.display_name
                """,
                (clean_id, clean_type, clean_name, ts),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT entity_id, entity_type, display_name, created_at "
                "FROM entities WHERE entity_id = ?",
                (clean_id,),
            ).fetchone()
        return KgEntity(
            entity_id=str(row["entity_id"]),
            entity_type=str(row["entity_type"]),
            display_name=str(row["display_name"]),
            created_at=str(row["created_at"]),
        )

    def _ensure_entity(self, entity_id: str, entity_type: str, ts: str) -> None:
        self._conn.execute(
            """
            INSERT OR IGNORE INTO entities (entity_id, entity_type, display_name, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (entity_id, entity_type, entity_id, ts),
        )

    def _insert_fact_row(self, fact: KgFact) -> None:
        self._conn.execute(
            """
            INSERT INTO kg_facts (
                fact_id, subject, predicate, object, confidence,
                source_taint, valid_from, valid_to, recorded_from, recorded_to
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fact.fact_id,
                fact.subject,
                fact.predicate,
                fact.object,
                fact.confidence,
                int(fact.source_taint),
                fact.valid_from,
                fact.valid_to,
                fact.recorded_from,
                fact.recorded_to,
            ),
        )

    def _supersede_overlapping(
        self,
        subject: str,
        predicate: str,
        new_valid_from: str,
        new_valid_to: str | None,
        rec_ts: str,
    ) -> str:
        rows = self._conn.execute(
            """
            SELECT fact_id, subject, predicate, object, confidence,
                   source_taint, valid_from, valid_to, recorded_from, recorded_to
            FROM kg_facts
            WHERE subject = ? AND predicate = ? AND recorded_to IS NULL
            """,
            (subject, predicate),
        ).fetchall()
        effective_rec = rec_ts
        overlapping = [
            _row_to_fact(row)
            for row in rows
            if _intervals_overlap(
                str(row["valid_from"]),
                None if row["valid_to"] is None else str(row["valid_to"]),
                new_valid_from,
                new_valid_to,
            )
        ]
        for old in overlapping:
            effective_rec = _advance_if_tied(effective_rec, old.recorded_from)
        for old in overlapping:
            self._conn.execute(
                "UPDATE kg_facts SET recorded_to = ? WHERE fact_id = ?",
                (effective_rec, old.fact_id),
            )
            self._emit_remainder_versions(old, new_valid_from, new_valid_to, effective_rec)
        return effective_rec

    def _emit_remainder_versions(
        self,
        old: KgFact,
        cut_start: str,
        cut_end: str | None,
        rec_ts: str,
    ) -> None:
        if old.valid_from < cut_start:
            self._insert_fact_row(
                old.model_copy(
                    update={
                        "fact_id": uuid.uuid4().hex,
                        "valid_to": cut_start,
                        "recorded_from": rec_ts,
                        "recorded_to": None,
                    }
                )
            )
        if cut_end is not None and (old.valid_to is None or old.valid_to > cut_end):
            self._insert_fact_row(
                old.model_copy(
                    update={
                        "fact_id": uuid.uuid4().hex,
                        "valid_from": cut_end,
                        "recorded_from": rec_ts,
                        "recorded_to": None,
                    }
                )
            )

    def _validate_interval(
        self,
        valid_from: datetime | str | None,
        valid_to: datetime | str | None,
        confidence: float,
    ) -> tuple[str, str | None]:
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("confidence must be within [0.0, 1.0]")
        v_from = _normalize_iso(valid_from)
        v_to = None if valid_to is None else _normalize_iso(valid_to)
        if v_to is not None and v_to <= v_from:
            raise ValueError("valid_to must be strictly after valid_from")
        return v_from, v_to

    def assert_fact(
        self,
        subject: str,
        predicate: str,
        object: str,
        *,
        valid_from: datetime | str | None = None,
        valid_to: datetime | str | None = None,
        recorded_at: datetime | str | None = None,
        confidence: float = 1.0,
        source_taint: TaintLevel = TaintLevel.INTERNAL_MEMORY,
        entity_type: str = "entity",
        supersede: bool = True,
        fact_id: str | None = None,
    ) -> KgFact:
        """Assert a bi-temporal fact, closing prior overlapping versions without erasing them."""
        v_from, v_to = self._validate_interval(valid_from, valid_to, confidence)
        clean_subject = self._scrubber.scrub(subject)
        clean_predicate = self._scrubber.scrub(predicate)
        clean_object = self._scrubber.scrub(object)
        clean_type = self._scrubber.scrub(entity_type)
        rec_ts = _normalize_iso(recorded_at)
        with self._lock:
            self._ensure_entity(clean_subject, clean_type, rec_ts)
            if supersede:
                rec_ts = self._supersede_overlapping(
                    clean_subject, clean_predicate, v_from, v_to, rec_ts
                )
            fact = KgFact(
                fact_id=fact_id if fact_id is not None else uuid.uuid4().hex,
                subject=clean_subject,
                predicate=clean_predicate,
                object=clean_object,
                confidence=confidence,
                source_taint=source_taint,
                valid_from=v_from,
                valid_to=v_to,
                recorded_from=rec_ts,
                recorded_to=None,
            )
            self._insert_fact_row(fact)
            self._conn.commit()
        return fact

    def invalidate_fact(
        self,
        fact_id: str,
        *,
        valid_to: datetime | str | None = None,
        recorded_at: datetime | str | None = None,
    ) -> KgFact:
        """Close a currently believed fact at `valid_to`, preserving its prior record history."""
        v_to = _normalize_iso(valid_to)
        rec_ts = _normalize_iso(recorded_at)
        with self._lock:
            row = self._conn.execute(
                """
                SELECT fact_id, subject, predicate, object, confidence,
                       source_taint, valid_from, valid_to, recorded_from, recorded_to
                FROM kg_facts WHERE fact_id = ?
                """,
                (fact_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"fact_id not found: {fact_id}")
            old = _row_to_fact(row)
            if old.recorded_to is not None:
                raise ValueError(f"fact_id is already superseded: {fact_id}")
            effective_rec = _advance_if_tied(rec_ts, old.recorded_from)
            self._conn.execute(
                "UPDATE kg_facts SET recorded_to = ? WHERE fact_id = ?",
                (effective_rec, old.fact_id),
            )
            if v_to > old.valid_from:
                bounded = old.model_copy(
                    update={
                        "fact_id": uuid.uuid4().hex,
                        "valid_to": v_to,
                        "recorded_from": effective_rec,
                        "recorded_to": None,
                    }
                )
                self._insert_fact_row(bounded)
                result = bounded
            else:
                result = old.model_copy(update={"recorded_to": effective_rec})
            self._conn.commit()
        return result

    def query_as_of(
        self,
        subject: str | None = None,
        predicate: str | None = None,
        *,
        valid_at: datetime | str | None = None,
        recorded_at: datetime | str | None = None,
    ) -> list[KgFact]:
        """Return facts true at `valid_at` as believed at `recorded_at`."""
        v_ts = _normalize_iso(valid_at)
        r_ts = None if recorded_at is None else _normalize_iso(recorded_at)
        clean_subject = None if subject is None else self._scrubber.scrub(subject)
        clean_predicate = None if predicate is None else self._scrubber.scrub(predicate)
        sql = """
            SELECT fact_id, subject, predicate, object, confidence,
                   source_taint, valid_from, valid_to, recorded_from, recorded_to
            FROM kg_facts
            WHERE valid_from <= ?
              AND (valid_to IS NULL OR valid_to > ?)
              AND (
                  (? IS NULL AND recorded_to IS NULL)
                  OR (? IS NOT NULL AND recorded_from <= ?
                      AND (recorded_to IS NULL OR recorded_to > ?))
              )
              AND (? IS NULL OR subject = ?)
              AND (? IS NULL OR predicate = ?)
            ORDER BY valid_from ASC, recorded_from ASC
        """
        params = (
            v_ts,
            v_ts,
            r_ts,
            r_ts,
            r_ts,
            r_ts,
            clean_subject,
            clean_subject,
            clean_predicate,
            clean_predicate,
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_fact(row) for row in rows]

    def commitments(
        self,
        active_at: datetime | str | None = None,
        *,
        recorded_at: datetime | str | None = None,
    ) -> list[KgFact]:
        """Return active commitment facts (by commitment predicate or entity type)."""
        v_ts = _normalize_iso(active_at)
        r_ts = None if recorded_at is None else _normalize_iso(recorded_at)
        sql = """
            SELECT f.fact_id, f.subject, f.predicate, f.object, f.confidence,
                   f.source_taint, f.valid_from, f.valid_to, f.recorded_from, f.recorded_to
            FROM kg_facts AS f
            JOIN entities AS e ON e.entity_id = f.subject
            WHERE f.valid_from <= ?
              AND (f.valid_to IS NULL OR f.valid_to > ?)
              AND (
                  (? IS NULL AND f.recorded_to IS NULL)
                  OR (? IS NOT NULL AND f.recorded_from <= ?
                      AND (f.recorded_to IS NULL OR f.recorded_to > ?))
              )
              AND (
                  lower(f.predicate) IN (
                      'commitment', 'committed_to', 'deadline', 'owes', 'promised', 'todo'
                  )
                  OR lower(e.entity_type) = 'commitment'
              )
            ORDER BY f.valid_from ASC, f.recorded_from ASC
        """
        params = (v_ts, v_ts, r_ts, r_ts, r_ts, r_ts)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_fact(row) for row in rows]

    def history(
        self,
        subject: str | None = None,
        predicate: str | None = None,
    ) -> list[KgFact]:
        """Return all stored fact versions, including superseded and invalidated rows."""
        clean_subject = None if subject is None else self._scrubber.scrub(subject)
        clean_predicate = None if predicate is None else self._scrubber.scrub(predicate)
        sql = """
            SELECT fact_id, subject, predicate, object, confidence,
                   source_taint, valid_from, valid_to, recorded_from, recorded_to
            FROM kg_facts
            WHERE (? IS NULL OR subject = ?)
              AND (? IS NULL OR predicate = ?)
            ORDER BY recorded_from ASC, valid_from ASC
        """
        params = (clean_subject, clean_subject, clean_predicate, clean_predicate)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_fact(row) for row in rows]

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> TemporalKnowledgeGraph:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
