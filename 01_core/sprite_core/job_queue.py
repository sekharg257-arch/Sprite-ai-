"""Durable single-job SQLite agent queue with strict concurrency=1 and verification gate."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4
from weakref import WeakKeyDictionary

from sprite_core.policy import redact_secrets

INTERRUPTED_NOTE = "Interrupted by restart — confirm to resume"
VERIFICATION_ERROR = "verification_required_before_done"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS agent_jobs (
    job_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    bot_id TEXT NOT NULL DEFAULT 'planner',
    status TEXT NOT NULL,
    step TEXT NOT NULL DEFAULT '',
    steps_json TEXT NOT NULL DEFAULT '[]',
    plan_text TEXT NOT NULL DEFAULT '',
    verification_log TEXT NOT NULL DEFAULT '',
    tests_passed INTEGER,
    approval_proposal_id TEXT,
    error TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_jobs_status ON agent_jobs(status);
CREATE INDEX IF NOT EXISTS idx_agent_jobs_created ON agent_jobs(created_at DESC);
"""


class JobStatus(StrEnum):
    """Lifecycle states for durable single-job agent execution."""

    PENDING = "PENDING"
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    TESTING = "TESTING"
    VERIFYING = "VERIFYING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    PAUSED = "PAUSED"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


ACTIVE_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.PLANNING,
        JobStatus.EXECUTING,
        JobStatus.TESTING,
        JobStatus.VERIFYING,
    }
)
TERMINAL_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.DONE,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
    }
)
RESUMABLE_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.PAUSED,
        JobStatus.WAITING_APPROVAL,
    }
)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _parse_status(status: JobStatus | str) -> JobStatus:
    if isinstance(status, JobStatus):
        return status
    try:
        return JobStatus(status.strip().upper())
    except ValueError as exc:
        raise ValueError(f"invalid_job_status:{status}") from exc


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    raw_steps = row["steps_json"] or "[]"
    try:
        parsed_steps = json.loads(raw_steps)
        steps = [str(item) for item in parsed_steps] if isinstance(parsed_steps, list) else []
    except json.JSONDecodeError:
        steps = []
    passed_raw = row["tests_passed"]
    tests_passed: bool | None = None if passed_raw is None else bool(passed_raw)
    return {
        "job_id": str(row["job_id"]),
        "title": str(row["title"]),
        "goal": str(row["goal"]),
        "bot_id": str(row["bot_id"]),
        "status": str(row["status"]),
        "step": str(row["step"]),
        "steps": steps,
        "plan_text": str(row["plan_text"]),
        "verification_log": str(row["verification_log"]),
        "tests_passed": tests_passed,
        "approval_proposal_id": row["approval_proposal_id"],
        "error": row["error"],
        "note": str(row["note"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _open_connection(db_path: Path | str | sqlite3.Connection) -> tuple[sqlite3.Connection, bool]:
    if isinstance(db_path, sqlite3.Connection):
        db_path.row_factory = sqlite3.Row
        return db_path, False
    raw = str(db_path)
    is_memory = raw == ":memory:" or raw.startswith("file::memory:")
    if not is_memory:
        Path(raw).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(raw, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if not is_memory:
        conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn, True


def _redact_optional(value: str | None) -> str | None:
    return None if value is None else redact_secrets(value)


def _check_verification(verification_log: str, tests_passed: bool | None) -> None:
    if not verification_log.strip() or tests_passed is not True:
        raise ValueError(VERIFICATION_ERROR)


@dataclass
class _RunningHandle:
    cancel_event: asyncio.Event
    task: asyncio.Task[Any] | None = None


class JobRunnerContext:
    """Scoped handle handed to a single job executor running under concurrency=1."""

    def __init__(
        self,
        queue: JobQueue,
        job_id: str,
        job: dict[str, Any],
        cancel_event: asyncio.Event,
    ) -> None:
        self.queue = queue
        self.job_id = job_id
        self.title = str(job["title"])
        self.goal = str(job["goal"])
        self.bot_id = str(job["bot_id"])
        self.steps: list[str] = list(job["steps"])
        self.cancel_event = cancel_event

    def is_cancelled(self) -> bool:
        if self.cancel_event.is_set():
            return True
        current = self.queue.get(self.job_id)
        return current is None or current["status"] == JobStatus.CANCELLED.value

    async def checkpoint(
        self,
        status: JobStatus | str,
        *,
        step: str | None = None,
        plan_text: str | None = None,
        verification_log: str | None = None,
        tests_passed: bool | None = None,
        approval_proposal_id: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        if self.is_cancelled():
            raise asyncio.CancelledError("job_cancelled")
        return self.queue.transition(
            self.job_id,
            status,
            step=step,
            plan_text=plan_text,
            verification_log=verification_log,
            tests_passed=tests_passed,
            approval_proposal_id=approval_proposal_id,
            note=note,
        )

    def request_approval(
        self,
        proposal_id: str,
        *,
        step: str = "awaiting_approval",
        note: str = "Approval required before continuing",
    ) -> dict[str, Any]:
        return self.queue.transition(
            self.job_id,
            JobStatus.WAITING_APPROVAL,
            step=step,
            approval_proposal_id=proposal_id,
            note=note,
        )


class JobQueue:
    """SQLite-backed durable agent job queue enforcing concurrency=1 and verification."""

    CONCURRENCY: int = 1

    def __init__(self, db_path: Path | str | sqlite3.Connection = ":memory:") -> None:
        self.concurrency = self.CONCURRENCY
        self._conn, self._owns_conn = _open_connection(db_path)
        self._lock = threading.RLock()
        self._semaphores: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            WeakKeyDictionary()
        )
        self._running: dict[str, _RunningHandle] = {}
        with self._lock:
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.commit()
        self.recovered_count = self._recover_interrupted_jobs()

    def close(self) -> None:
        if self._owns_conn:
            with self._lock:
                self._conn.close()

    def _get_loop_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        with self._lock:
            sem = self._semaphores.get(loop)
            if sem is None:
                sem = asyncio.Semaphore(self.CONCURRENCY)
                self._semaphores[loop] = sem
            return sem

    def _recover_interrupted_jobs(self) -> int:
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        active_vals = [s.value for s in ACTIVE_STATUSES]
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE agent_jobs SET status = ?, note = ?, updated_at = ? "  # noqa: S608
                f"WHERE status IN ({placeholders})",
                [JobStatus.PAUSED.value, INTERRUPTED_NOTE, _utc_now(), *active_vals],
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def _fetch_row(self, job_id: str) -> sqlite3.Row | None:
        row = self._conn.execute(
            "SELECT * FROM agent_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        return row if isinstance(row, sqlite3.Row) else None

    def _active_job_id_locked(self) -> str | None:
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        active_vals = [s.value for s in ACTIVE_STATUSES]
        row = self._conn.execute(
            f"SELECT job_id FROM agent_jobs WHERE status IN ({placeholders}) "  # noqa: S608
            "ORDER BY updated_at ASC LIMIT 1",
            active_vals,
        ).fetchone()
        return None if row is None else str(row["job_id"])

    def _signal_cancel_locked(self, job_id: str) -> None:
        handle = self._running.get(job_id)
        if handle is None:
            return
        handle.cancel_event.set()
        if handle.task is not None and not handle.task.done():
            handle.task.cancel()

    def enqueue(
        self,
        title: str,
        goal: str,
        bot_id: str = "planner",
        steps: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        clean_title = redact_secrets(title.strip())
        clean_goal = redact_secrets(goal.strip())
        if not clean_title or not clean_goal:
            raise ValueError("title_and_goal_required")
        clean_steps = [redact_secrets(str(s)) for s in (steps or [])]
        now = _utc_now()
        job_id = f"job-{uuid4().hex[:12]}"
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO agent_jobs (
                    job_id, title, goal, bot_id, status, step, steps_json,
                    plan_text, verification_log, tests_passed, approval_proposal_id,
                    error, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '', '', NULL, NULL, NULL, '', ?, ?)
                """,
                (
                    job_id,
                    clean_title,
                    clean_goal,
                    bot_id.strip().lower() or "planner",
                    JobStatus.PENDING.value,
                    "queued",
                    json.dumps(clean_steps),
                    now,
                    now,
                ),
            )
            self._conn.commit()
            row = self._fetch_row(job_id)
        assert row is not None
        return _row_to_dict(row)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._fetch_row(job_id)
        return None if row is None else _row_to_dict(row)

    def list_jobs(self, limit: int = 30) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM agent_jobs ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def active_job_id(self) -> str | None:
        with self._lock:
            return self._active_job_id_locked()

    def _compute_transition_fields(
        self,
        row: sqlite3.Row,
        target: JobStatus,
        *,
        step: str | None,
        plan_text: str | None,
        verification_log: str | None,
        tests_passed: bool | None,
        approval_proposal_id: str | None,
        error: str | None,
        note: str | None,
    ) -> tuple[Any, ...]:
        new_step = str(row["step"]) if step is None else redact_secrets(step)
        new_plan = str(row["plan_text"]) if plan_text is None else redact_secrets(plan_text)
        new_vlog = (
            str(row["verification_log"])
            if verification_log is None
            else redact_secrets(verification_log)
        )
        if tests_passed is None:
            new_passed: int | None = row["tests_passed"]
            passed_bool: bool | None = None if new_passed is None else (new_passed == 1)
        else:
            if not isinstance(tests_passed, bool):
                raise ValueError("tests_passed_must_be_bool")
            new_passed = 1 if tests_passed else 0
            passed_bool = tests_passed
        if target == JobStatus.DONE:
            _check_verification(new_vlog, passed_bool)
        new_prop = (
            row["approval_proposal_id"] if approval_proposal_id is None else approval_proposal_id
        )
        new_error = row["error"] if error is None else _redact_optional(error)
        new_note = str(row["note"]) if note is None else redact_secrets(note)
        return (target.value, new_step, new_plan, new_vlog, new_passed, new_prop, new_error, new_note)

    def transition(
        self,
        job_id: str,
        status: JobStatus | str,
        *,
        step: str | None = None,
        plan_text: str | None = None,
        verification_log: str | None = None,
        tests_passed: bool | None = None,
        approval_proposal_id: str | None = None,
        error: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        target = _parse_status(status)
        with self._lock:
            row = self._require_transitionable(job_id, target)
            fields = self._compute_transition_fields(
                row,
                target,
                step=step,
                plan_text=plan_text,
                verification_log=verification_log,
                tests_passed=tests_passed,
                approval_proposal_id=approval_proposal_id,
                error=error,
                note=note,
            )
            self._conn.execute(
                "UPDATE agent_jobs SET status=?, step=?, plan_text=?, verification_log=?, "
                "tests_passed=?, approval_proposal_id=?, error=?, note=?, updated_at=? "
                "WHERE job_id=?",
                (*fields, _utc_now(), job_id),
            )
            self._conn.commit()
            updated = self._fetch_row(job_id)
        assert updated is not None
        return _row_to_dict(updated)

    def _require_transitionable(self, job_id: str, target: JobStatus) -> sqlite3.Row:
        row = self._fetch_row(job_id)
        if row is None:
            raise KeyError(f"job_not_found:{job_id}")
        current = JobStatus(str(row["status"]))
        if current in TERMINAL_STATUSES:
            raise ValueError(f"invalid_transition:{current.value}->{target.value}")
        if target in ACTIVE_STATUSES:
            other = self._active_job_id_locked()
            if other is not None and other != job_id:
                raise RuntimeError(f"concurrency_limit_reached:{other}")
        return row

    def mark_done(
        self,
        job_id: str,
        verification_log: str | None = None,
        *,
        tests_passed: bool | None = None,
        step: str | None = "verified",
    ) -> dict[str, Any]:
        with self._lock:
            row = self._fetch_row(job_id)
            if row is None:
                raise KeyError(f"job_not_found:{job_id}")
            eff_log = (
                str(row["verification_log"])
                if verification_log is None
                else redact_secrets(verification_log)
            )
            eff_passed = (
                (row["tests_passed"] == 1)
                if tests_passed is None
                else (tests_passed is True)
            )
            _check_verification(eff_log, eff_passed)
            return self.transition(
                job_id,
                JobStatus.DONE,
                step=step,
                verification_log=eff_log,
                tests_passed=True,
                error="",
            )

    def cancel(self, job_id: str, reason: str = "cancelled_by_user") -> dict[str, Any]:
        clean_reason = redact_secrets(reason)
        with self._lock:
            row = self._fetch_row(job_id)
            if row is None:
                raise KeyError(f"job_not_found:{job_id}")
            current = JobStatus(str(row["status"]))
            if current in TERMINAL_STATUSES:
                return _row_to_dict(row)
            updated = self.transition(
                job_id,
                JobStatus.CANCELLED,
                step="cancelled",
                error=clean_reason,
                note=f"Cancelled: {clean_reason}",
            )
            self._signal_cancel_locked(job_id)
            return updated

    def cancel_active(self, reason: str = "kill_switch") -> int:
        clean_reason = redact_secrets(reason)
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        active_vals = [s.value for s in ACTIVE_STATUSES]
        with self._lock:
            rows = self._conn.execute(
                f"SELECT job_id FROM agent_jobs WHERE status IN ({placeholders})",  # noqa: S608
                active_vals,
            ).fetchall()
            job_ids = [str(r["job_id"]) for r in rows]
            for job_id in job_ids:
                self.cancel(job_id, reason=clean_reason)
            return len(job_ids)

    def resume(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._fetch_row(job_id)
            if row is None:
                raise KeyError(f"job_not_found:{job_id}")
            current = JobStatus(str(row["status"]))
            if current not in RESUMABLE_STATUSES:
                raise ValueError(f"cannot_resume_from:{current.value}")
            return self.transition(
                job_id,
                JobStatus.PENDING,
                step="resumed",
                note="",
                error="",
            )

    def _claim_next_pending(self) -> dict[str, Any] | None:
        with self._lock:
            if self._active_job_id_locked() is not None:
                return None
            row = self._conn.execute(
                "SELECT job_id FROM agent_jobs WHERE status = ? "
                "ORDER BY created_at ASC, rowid ASC LIMIT 1",
                (JobStatus.PENDING.value,),
            ).fetchone()
            if row is None:
                return None
            return self.transition(str(row["job_id"]), JobStatus.PLANNING, step="starting")

    def _finalize_executor_result(self, job_id: str, result: dict[str, Any]) -> dict[str, Any]:
        current = self.get(job_id)
        if current is None:
            raise KeyError(f"job_not_found:{job_id}")
        cur_status = JobStatus(current["status"])
        if cur_status in TERMINAL_STATUSES or cur_status in RESUMABLE_STATUSES:
            return current
        requested = result.get("status")
        if requested is not None:
            target = _parse_status(str(requested))
            if target == JobStatus.WAITING_APPROVAL:
                return self.transition(
                    job_id,
                    JobStatus.WAITING_APPROVAL,
                    step=str(result.get("step") or "awaiting_approval"),
                    approval_proposal_id=result.get("approval_proposal_id"),
                    note=str(result.get("note") or "Approval required"),
                )
            if target == JobStatus.PAUSED:
                return self.transition(
                    job_id,
                    JobStatus.PAUSED,
                    step=str(result.get("step") or "paused"),
                    note=str(result.get("note") or "Paused"),
                )
            if target == JobStatus.FAILED:
                return self.transition(
                    job_id,
                    JobStatus.FAILED,
                    step=str(result.get("step") or "failed"),
                    error=str(result.get("error") or "executor_failed"),
                )
            if target == JobStatus.CANCELLED:
                return self.cancel(job_id, reason=str(result.get("error") or "cancelled"))
        vlog = result.get("verification_log")
        passed = result.get("tests_passed")
        try:
            return self.mark_done(
                job_id,
                None if vlog is None else str(vlog),
                tests_passed=passed if isinstance(passed, bool) else None,
                step=str(result.get("step") or "verified"),
            )
        except ValueError as exc:
            return self.transition(job_id, JobStatus.FAILED, step="verification_failed", error=str(exc))

    def _cancel_if_nonterminal(self, job_id: str, reason: str) -> None:
        current = self.get(job_id)
        if current is None:
            return
        cur_status = JobStatus(current["status"])
        if cur_status not in TERMINAL_STATUSES and cur_status not in RESUMABLE_STATUSES:
            self.cancel(job_id, reason=reason)

    async def run_next(
        self,
        executor: Callable[[JobRunnerContext], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any] | None:
        async with self._get_loop_semaphore():
            job = self._claim_next_pending()
            if job is None:
                return None
            job_id = str(job["job_id"])
            handle = _RunningHandle(cancel_event=asyncio.Event(), task=asyncio.current_task())
            with self._lock:
                self._running[job_id] = handle
            ctx = JobRunnerContext(self, job_id, job, handle.cancel_event)
            try:
                raw_result = await executor(ctx)
                result = dict(raw_result) if isinstance(raw_result, dict) else {}
                return self._finalize_executor_result(job_id, result)
            except asyncio.CancelledError:
                self._cancel_if_nonterminal(job_id, reason="cancelled_during_execution")
                raise
            except Exception as exc:
                current = self.get(job_id)
                if current is not None and JobStatus(current["status"]) not in TERMINAL_STATUSES:
                    return self.transition(
                        job_id,
                        JobStatus.FAILED,
                        step="error",
                        error=f"{type(exc).__name__}: {exc}",
                    )
                return current
            finally:
                with self._lock:
                    self._running.pop(job_id, None)

    def snapshot(self, limit: int = 30) -> dict[str, Any]:
        return {
            "jobs": self.list_jobs(limit=limit),
            "active_job_id": self.active_job_id(),
            "concurrency": self.CONCURRENCY,
        }
