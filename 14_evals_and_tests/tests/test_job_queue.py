from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from sprite_core.job_queue import (
    INTERRUPTED_NOTE,
    VERIFICATION_ERROR,
    JobQueue,
    JobRunnerContext,
    JobStatus,
)


def test_enqueue_get_list_snapshot_and_secret_redaction(tmp_path: Path) -> None:
    secret_tok = "sk-" + "Z" * 24
    bearer_tok = "Bearer " + "q" * 24
    q = JobQueue(tmp_path / "jobs.db")
    try:
        job = q.enqueue(
            "Ship feature",
            f"Use {secret_tok} to test",
            bot_id="coder",
            steps=["plan", f"check {bearer_tok}"],
        )
        assert job["status"] == JobStatus.PENDING.value
        assert job["bot_id"] == "coder"
        assert secret_tok not in job["goal"]
        assert "[REDACTED]" in job["goal"]
        assert bearer_tok not in job["steps"][1]

        fetched = q.get(job["job_id"])
        assert fetched is not None
        assert fetched["job_id"] == job["job_id"]
        assert q.get("job-missing") is None

        snap = q.snapshot()
        assert snap["concurrency"] == 1
        assert snap["active_job_id"] is None
        assert len(snap["jobs"]) == 1
        assert len(q.list_jobs(limit=10)) == 1
    finally:
        q.close()


def test_mandatory_verification_gate_blocks_done_without_evidence() -> None:
    q = JobQueue()
    try:
        job = q.enqueue("Verify me", "Run checks")
        jid = job["job_id"]
        q.transition(jid, JobStatus.PLANNING)

        with pytest.raises(ValueError, match=VERIFICATION_ERROR):
            q.mark_done(jid)

        with pytest.raises(ValueError, match=VERIFICATION_ERROR):
            q.mark_done(jid, verification_log="   ", tests_passed=True)

        with pytest.raises(ValueError, match=VERIFICATION_ERROR):
            q.mark_done(jid, verification_log="pytest output", tests_passed=False)

        with pytest.raises(ValueError, match=VERIFICATION_ERROR):
            q.transition(jid, JobStatus.DONE, verification_log="pytest ok", tests_passed=False)

        with pytest.raises(ValueError, match=VERIFICATION_ERROR):
            q.transition(jid, JobStatus.DONE, verification_log="", tests_passed=True)

        secret_gh = "ghp_" + "9" * 24
        done = q.mark_done(
            jid,
            verification_log=f"pytest passed with token {secret_gh}",
            tests_passed=True,
        )
        assert done["status"] == JobStatus.DONE.value
        assert done["tests_passed"] is True
        assert secret_gh not in done["verification_log"]
        assert "[REDACTED]" in done["verification_log"]
        assert q.active_job_id() is None
    finally:
        q.close()


def test_db_enforces_concurrency_one_and_terminal_transitions() -> None:
    q = JobQueue()
    try:
        j1 = q.enqueue("First", "Do first")
        j2 = q.enqueue("Second", "Do second")
        q.transition(j1["job_id"], JobStatus.EXECUTING, step="running")
        assert q.active_job_id() == j1["job_id"]

        with pytest.raises(RuntimeError, match="concurrency_limit_reached"):
            q.transition(j2["job_id"], JobStatus.PLANNING)

        q.mark_done(j1["job_id"], verification_log="ok", tests_passed=True)
        assert q.active_job_id() is None
        q.transition(j2["job_id"], JobStatus.PLANNING)
        assert q.active_job_id() == j2["job_id"]

        with pytest.raises(ValueError, match="invalid_transition"):
            q.transition(j1["job_id"], JobStatus.PENDING)
    finally:
        q.close()


def test_restart_recovery_pauses_leftover_active_jobs(tmp_path: Path) -> None:
    db_file = tmp_path / "durable.db"
    q1 = JobQueue(db_file)
    active = q1.enqueue("Active job", "Middle of run")
    pending = q1.enqueue("Pending job", "Waiting in queue")
    q1.transition(active["job_id"], JobStatus.EXECUTING, step="editing")
    q1.close()

    q2 = JobQueue(db_file)
    try:
        assert q2.recovered_count == 1
        assert q2.active_job_id() is None
        recovered = q2.get(active["job_id"])
        untouched = q2.get(pending["job_id"])
        assert recovered is not None
        assert recovered["status"] == JobStatus.PAUSED.value
        assert recovered["note"] == INTERRUPTED_NOTE
        assert untouched is not None
        assert untouched["status"] == JobStatus.PENDING.value

        resumed = q2.resume(active["job_id"])
        assert resumed["status"] == JobStatus.PENDING.value
    finally:
        q2.close()


def test_secret_redaction_on_plan_and_error() -> None:
    nv_tok = "nvapi-" + "x" * 24
    q = JobQueue()
    try:
        job = q.enqueue("Plan task", "Build plan")
        jid = job["job_id"]
        updated = q.transition(
            jid,
            JobStatus.PLANNING,
            plan_text=f"step 1 uses {nv_tok}",
            error=f"failed with {nv_tok}",
        )
        assert nv_tok not in updated["plan_text"]
        assert nv_tok not in str(updated["error"])
        assert "[REDACTED]" in updated["plan_text"]
    finally:
        q.close()


async def test_run_next_serializes_with_concurrency_one() -> None:
    q = JobQueue()
    try:
        q.enqueue("Job A", "First job")
        q.enqueue("Job B", "Second job")
        active_now = 0
        max_seen = 0
        order: list[str] = []

        async def executor(ctx: JobRunnerContext) -> dict[str, object]:
            nonlocal active_now, max_seen
            active_now += 1
            max_seen = max(max_seen, active_now)
            order.append(ctx.title)
            await ctx.checkpoint(JobStatus.EXECUTING, step="work")
            await asyncio.sleep(0.03)
            await ctx.checkpoint(JobStatus.TESTING, step="test")
            active_now -= 1
            return {"verification_log": f"{ctx.title} passed", "tests_passed": True}

        r1, r2 = await asyncio.gather(q.run_next(executor), q.run_next(executor))
        assert max_seen == 1
        assert order == ["Job A", "Job B"]
        assert r1 is not None and r1["status"] == JobStatus.DONE.value
        assert r2 is not None and r2["status"] == JobStatus.DONE.value
        assert await q.run_next(executor) is None
    finally:
        q.close()


async def test_run_next_handles_hitl_approval_and_resume() -> None:
    q = JobQueue()
    try:
        job = q.enqueue("Deploy draft", "Needs confirmation", bot_id="coder")
        attempts = 0

        async def executor(ctx: JobRunnerContext) -> dict[str, object]:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                ctx.request_approval("prop-42", step="confirm_apply")
                return {}
            await ctx.checkpoint(JobStatus.VERIFYING, step="post_approval_verify")
            return {"verification_log": "approved and verified", "tests_passed": True}

        paused = await q.run_next(executor)
        assert paused is not None
        assert paused["status"] == JobStatus.WAITING_APPROVAL.value
        assert paused["approval_proposal_id"] == "prop-42"
        assert q.active_job_id() is None

        resumed = q.resume(job["job_id"])
        assert resumed["status"] == JobStatus.PENDING.value

        done = await q.run_next(executor)
        assert done is not None
        assert done["status"] == JobStatus.DONE.value
    finally:
        q.close()


async def test_run_next_rejects_done_without_verification() -> None:
    q = JobQueue()
    try:
        q.enqueue("Unverified", "Try finishing without tests")

        async def lazy_executor(ctx: JobRunnerContext) -> dict[str, object]:
            await ctx.checkpoint(JobStatus.EXECUTING, step="noop")
            return {}

        result = await q.run_next(lazy_executor)
        assert result is not None
        assert result["status"] == JobStatus.FAILED.value
        assert result["error"] == VERIFICATION_ERROR
        assert q.active_job_id() is None
    finally:
        q.close()


async def test_kill_switch_and_cancelled_error() -> None:
    q = JobQueue()
    try:
        job = q.enqueue("Long job", "Wait forever")
        started = asyncio.Event()

        async def sleeper(ctx: JobRunnerContext) -> dict[str, object]:
            await ctx.checkpoint(JobStatus.EXECUTING, step="sleeping")
            started.set()
            await asyncio.sleep(10)
            return {"verification_log": "never", "tests_passed": True}

        task = asyncio.create_task(q.run_next(sleeper))
        await started.wait()

        cancelled_count = q.cancel_active(reason="kill_switch")
        assert cancelled_count == 1
        with pytest.raises(asyncio.CancelledError):
            await task

        final = q.get(job["job_id"])
        assert final is not None
        assert final["status"] == JobStatus.CANCELLED.value
        assert final["error"] == "kill_switch"
        assert q.active_job_id() is None

        # Idempotent cancel on terminal job
        again = q.cancel(job["job_id"])
        assert again["status"] == JobStatus.CANCELLED.value
    finally:
        q.close()


def test_sqlite_connection_injection_and_validation_errors() -> None:
    import sqlite3

    conn = sqlite3.connect(":memory:")
    q = JobQueue(conn)
    try:
        with pytest.raises(ValueError, match="title_and_goal_required"):
            q.enqueue("  ", "goal")
        with pytest.raises(KeyError, match="job_not_found"):
            q.transition("job-none", JobStatus.PLANNING)
        with pytest.raises(ValueError, match="invalid_job_status"):
            j = q.enqueue("Valid", "Goal")
            q.transition(j["job_id"], "BOGUS")
        with pytest.raises(ValueError, match="cannot_resume_from"):
            q.resume(j["job_id"])
    finally:
        q.close()
        conn.close()
