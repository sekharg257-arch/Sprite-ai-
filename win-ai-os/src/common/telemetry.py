"""Redacted structured logging and tamper-evident SQLite WAL audit ledger."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from common.schemas import (
    AuditRecord,
    SideEffectClass,
    TaintLevel,
    canonical_json_bytes,
    sha256_hex,
)
from common.vault import SecretScrubber

GENESIS_HASH = "0" * 64

_AUDIT_DDL = """
CREATE TABLE IF NOT EXISTS audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    decision TEXT NOT NULL,
    kill_epoch INTEGER NOT NULL,
    taint_level INTEGER NOT NULL,
    side_effect_class TEXT,
    details_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;
"""


class AuditIntegrityError(RuntimeError):
    """Raised when the audit hash-chain verification detects tampering."""


class RedactingFormatter(logging.Formatter):
    """Log formatter scrubbing secrets from formatted messages and tracebacks."""

    def __init__(self, scrubber: SecretScrubber, fmt: str | None = None) -> None:
        super().__init__(fmt or "%(asctime)s %(levelname)s %(name)s %(message)s")
        self._scrubber = scrubber

    def format(self, record: logging.LogRecord) -> str:
        return self._scrubber.scrub(super().format(record))


def create_redacted_logger(
    name: str,
    scrubber: SecretScrubber,
    level: int = logging.INFO,
) -> logging.Logger:
    """Create a logger configured with a SecretScrubber-backed handler."""
    logger = logging.getLogger(name)
    logger.setLevel(level)
    if not any(isinstance(h.formatter, RedactingFormatter) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(RedactingFormatter(scrubber))
        logger.addHandler(handler)
    return logger


def _compute_entry_hash(
    *,
    seq: int,
    timestamp_utc: str,
    actor: str,
    action: str,
    decision: str,
    kill_epoch: int,
    taint_level: int,
    side_effect_class: str | None,
    details_json: str,
    prev_hash: str,
) -> str:
    payload = {
        "seq": seq,
        "timestamp_utc": timestamp_utc,
        "actor": actor,
        "action": action,
        "decision": decision,
        "kill_epoch": kill_epoch,
        "taint_level": taint_level,
        "side_effect_class": side_effect_class,
        "details_json": details_json,
        "prev_hash": prev_hash,
    }
    return sha256_hex(canonical_json_bytes(payload))


def _row_to_record(row: sqlite3.Row) -> AuditRecord:
    raw_side = row["side_effect_class"]
    return AuditRecord(
        seq=int(row["seq"]),
        timestamp_utc=str(row["timestamp_utc"]),
        actor=str(row["actor"]),
        action=str(row["action"]),
        decision=str(row["decision"]),
        kill_epoch=int(row["kill_epoch"]),
        taint_level=TaintLevel(int(row["taint_level"])),
        side_effect_class=None if raw_side is None else SideEffectClass(str(raw_side)),
        details=json.loads(str(row["details_json"])),
        prev_hash=str(row["prev_hash"]),
        entry_hash=str(row["entry_hash"]),
    )


class AuditStore:
    """Append-only SQLite WAL (synchronous=FULL) hash-chained audit ledger."""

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
            self._conn.executescript(_AUDIT_DDL)
            self._conn.commit()

    def _last_seq_and_hash(self) -> tuple[int, str]:
        row = self._conn.execute(
            "SELECT seq, entry_hash FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return 0, GENESIS_HASH
        return int(row["seq"]), str(row["entry_hash"])

    def _insert_record(self, record: AuditRecord, details_json: str) -> None:
        side_str = None if record.side_effect_class is None else record.side_effect_class.value
        self._conn.execute(
            """
            INSERT INTO audit_log (
                seq, timestamp_utc, actor, action, decision,
                kill_epoch, taint_level, side_effect_class,
                details_json, prev_hash, entry_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.seq,
                record.timestamp_utc,
                record.actor,
                record.action,
                record.decision,
                record.kill_epoch,
                int(record.taint_level),
                side_str,
                details_json,
                record.prev_hash,
                record.entry_hash,
            ),
        )
        self._conn.commit()

    def append(
        self,
        *,
        actor: str,
        action: str,
        decision: str,
        kill_epoch: int,
        taint_level: TaintLevel = TaintLevel.TRUSTED_OWNER,
        side_effect_class: SideEffectClass | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditRecord:
        """Append a scrubbed, SHA-256 hash-chained audit record synchronously."""
        clean_actor = self._scrubber.scrub(actor)
        clean_action = self._scrubber.scrub(action)
        clean_decision = self._scrubber.scrub(decision)
        clean_details: dict[str, Any] = self._scrubber.scrub_obj(details or {})
        details_json = canonical_json_bytes(clean_details).decode("utf-8")
        timestamp_utc = datetime.now(UTC).isoformat()
        side_str = None if side_effect_class is None else side_effect_class.value

        with self._lock:
            last_seq, prev_hash = self._last_seq_and_hash()
            next_seq = last_seq + 1
            entry_hash = _compute_entry_hash(
                seq=next_seq,
                timestamp_utc=timestamp_utc,
                actor=clean_actor,
                action=clean_action,
                decision=clean_decision,
                kill_epoch=kill_epoch,
                taint_level=int(taint_level),
                side_effect_class=side_str,
                details_json=details_json,
                prev_hash=prev_hash,
            )
            record = AuditRecord(
                seq=next_seq,
                timestamp_utc=timestamp_utc,
                actor=clean_actor,
                action=clean_action,
                decision=clean_decision,
                kill_epoch=kill_epoch,
                taint_level=taint_level,
                side_effect_class=side_effect_class,
                details=clean_details,
                prev_hash=prev_hash,
                entry_hash=entry_hash,
            )
            self._insert_record(record, details_json)
        return record

    def list_records(self, limit: int = 100, after_seq: int = 0) -> list[AuditRecord]:
        """Return ordered audit records after after_seq."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit_log WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (after_seq, limit),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def verify_integrity(self) -> tuple[bool, int, str | None]:
        """Verify full SHA-256 chain continuity; return (ok, count_or_seq, reason)."""
        expected_seq = 1
        expected_prev = GENESIS_HASH
        with self._lock:
            rows = self._conn.execute("SELECT * FROM audit_log ORDER BY seq ASC").fetchall()
        for row in rows:
            seq = int(row["seq"])
            if seq != expected_seq:
                return False, seq, f"sequence gap: expected {expected_seq}, got {seq}"
            prev_hash = str(row["prev_hash"])
            if prev_hash != expected_prev:
                return False, seq, "prev_hash mismatch"
            recomputed = _compute_entry_hash(
                seq=seq,
                timestamp_utc=str(row["timestamp_utc"]),
                actor=str(row["actor"]),
                action=str(row["action"]),
                decision=str(row["decision"]),
                kill_epoch=int(row["kill_epoch"]),
                taint_level=int(row["taint_level"]),
                side_effect_class=(
                    None if row["side_effect_class"] is None else str(row["side_effect_class"])
                ),
                details_json=str(row["details_json"]),
                prev_hash=prev_hash,
            )
            if recomputed != str(row["entry_hash"]):
                return False, seq, "entry_hash mismatch"
            expected_prev = recomputed
            expected_seq += 1
        return True, len(rows), None

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> AuditStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
