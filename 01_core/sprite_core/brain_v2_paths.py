"""Agent OS v2 fast-paths: temporal decisions, backups, single-job queue, and bots."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from sprite_core.backup import create_backup
from sprite_core.models import ActivityTag
from sprite_core.policy import redact_secrets
from sprite_memory.temporal import parse_time_window

_TIME_STRIP_RE = re.compile(
    r"\b(?:"
    r"what\s+did\s+(?:i|we)\s+decide(?:\s+about|\s+on)?|"
    r"show\s+(?:my\s+)?decisions?(?:\s+about|\s+from|\s+in)?|"
    r"list\s+decisions?(?:\s+about|\s+from|\s+in)?|"
    r"decisions?(?:\s+about|\s+from|\s+in)?|"
    r"(?:past|last)\s+\d{1,3}\s+days?|"
    r"on\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"yesterday|today|this\s+week|last\s+week|this\s+month|last\s+month|"
    r"from|during|about"
    r")\b",
    re.IGNORECASE,
)
_EXPLICIT_BOT_RE = re.compile(
    r"^\s*(?:(?:ask|use|tell)\s+[a-z]+\s+bot(?:\s+to\b|\s*[:,-]\s*|\s+)|[a-z]+\s+bot(?:\s*[:,-]\s*|\s+|$)|@[a-z]+(?:\s*[:,-]\s*|\s+|$))",
    re.IGNORECASE,
)
_LOG_DECISION_RE = re.compile(
    r"^(?:log\s+decision\s*[:\-]\s*|remember\s+that\s+i\s+decided(?:\s+to)?\s+|i\s+decided\s+to\s+)(.+)$",
    re.IGNORECASE,
)
_RECALL_DECISION_RE = re.compile(
    r"^(?:what\s+did\s+(?:i|we)\s+decide\b.*|decisions?\s+(?:today|yesterday|this\s+week|last\s+week|this\s+month|last\s+month|(?:past|last)\s+\d{1,3}\s+days?)\b.*|list\s+decisions?|show\s+decisions?)$",
    re.IGNORECASE,
)
_CANCEL_JOB_RE = re.compile(r"^(?:cancel|stop)\s+job(?:\s+(job-[a-z0-9]+))?$", re.IGNORECASE)
_BACKUP_PHRASES = frozenset({"backup memory", "create backup", "make backup", "make a backup", "backup data"})
_LIST_JOBS_PHRASES = frozenset({"list jobs", "show jobs", "job status", "jobs status", "active job"})
_LIST_BOTS_PHRASES = frozenset({"list bots", "show bots", "available bots", "bots"})


def resolve_backup_dir(memory: Any, fallback: Path | None = None) -> Path:
    """Resolve the active data directory for SQLite backup snapshots without polluting prod in tests."""
    db_path = str(getattr(memory, "db_path", "") or "")
    if db_path and db_path != ":memory:":
        return Path(db_path).resolve().parent
    if fallback is not None:
        return Path(fallback)
    return Path(__file__).resolve().parents[2] / "data"


def extract_decision_query(text: str) -> tuple[str, str | None, str | None, str]:
    """Extract topic FTS query and UTC (since_iso, until_iso, label) from temporal text."""
    since_iso, until_iso, label = parse_time_window(text)
    if not label and not re.search(r"\bdecide|decision", text, re.IGNORECASE):
        return text.strip(), None, None, ""
    stripped = _TIME_STRIP_RE.sub(" ", text)
    cleaned = re.sub(r"[^A-Za-z0-9_\s-]+", " ", stripped)
    topic_query = " ".join(cleaned.split()).strip()
    return topic_query, since_iso, until_iso, label


def _split_decision(raw: str) -> tuple[str, str]:
    cleaned = raw.strip(" .")
    if ":" in cleaned:
        head, tail = cleaned.split(":", 1)
        if head.strip() and tail.strip():
            return head.strip()[:60], tail.strip()
    topic = " ".join(cleaned.split()[:5])[:48] or "decision"
    return topic, cleaned


def _format_bytes(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    return f"{max(1, round(size / 1024))} KB"


def _handle_decisions(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    if m_log := _LOG_DECISION_RE.match(text):
        topic, decision = _split_decision(m_log.group(1))
        if not decision:
            return None
        saved = brain.memory.record_decision("owner", topic, decision, source="voice")
        return {
            "reply": f"Logged decision under '{saved['topic']}': {redact_secrets(saved['decision'])}.",
            "tool": "decisions_record",
            "activity": ActivityTag.COGNITION,
        }
    if _RECALL_DECISION_RE.match(low):
        topic_q, since_iso, until_iso, label = extract_decision_query(text)
        rows = brain.memory.search_decisions(
            query=topic_q,
            user_id="owner",
            since_iso=since_iso,
            until_iso=until_iso,
            limit=8,
        )
        scope = f" from {label}" if label else ""
        if not rows:
            return {"reply": f"No decisions recorded{scope}.", "tool": "decisions_search"}
        parts = [f"{str(r['created_at'])[:10]} — {r['topic']}: {r['decision']}" for r in rows[:4]]
        return {
            "reply": f"Decisions{scope} ({len(rows)}): " + "; ".join(parts) + ".",
            "tool": "decisions_search",
            "activity": ActivityTag.COGNITION,
        }
    return None


def _handle_backup(brain: Any, low: str) -> dict[str, Any] | None:
    if low not in _BACKUP_PHRASES:
        return None
    target = resolve_backup_dir(brain.memory)
    res = create_backup(target)
    size_label = _format_bytes(int(res.get("bytes", 0)))
    return {
        "reply": f"Created local backup ({size_label}, {res.get('kept', 1)} kept). Vault secrets excluded.",
        "tool": "backup_create",
        "activity": ActivityTag.SENTRY,
    }


def _handle_jobs(brain: Any, low: str) -> dict[str, Any] | None:
    queue = getattr(brain, "job_queue", None)
    if queue is None:
        return None
    if low in _LIST_JOBS_PHRASES:
        snap = queue.snapshot(limit=8)
        jobs = snap.get("jobs") or []
        if not jobs:
            return {"reply": "No agent jobs queued or recorded right now.", "tool": "job_status"}
        active = snap.get("active_job_id") or "none"
        summary = "; ".join(f"{j['job_id']} ({j['status']}: {j['title']})" for j in jobs[:4])
        return {
            "reply": f"Jobs (active: {active}, concurrency 1): {summary}.",
            "tool": "job_status",
            "activity": ActivityTag.SENTRY,
        }
    if m_cancel := _CANCEL_JOB_RE.match(low):
        target_id = m_cancel.group(1)
        if target_id:
            try:
                job = queue.cancel(target_id, reason="voice_cancel")
                return {"reply": f"Cancelled job {job['job_id']} ({job['status']}).", "tool": "job_cancel"}
            except KeyError:
                return {"reply": f"Job '{target_id}' was not found.", "tool": "job_cancel"}
        count = queue.cancel_active("voice_cancel")
        if count == 0:
            pending = next((j for j in queue.list_jobs(limit=10) if j["status"] == "PENDING"), None)
            if pending is not None:
                queue.cancel(str(pending["job_id"]), reason="voice_cancel")
                count = 1
        return {
            "reply": f"Cancelled {count} job(s)." if count else "No active or pending jobs to cancel.",
            "tool": "job_cancel",
            "activity": ActivityTag.SENTRY,
        }
    return None


async def _handle_bots(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    registry = getattr(brain, "bots", None)
    if registry is None:
        return None
    if low in _LIST_BOTS_PHRASES:
        items = registry.list_bots()
        names = ", ".join(f"{b['name']} ({b['bot_id']})" for b in items)
        return {
            "reply": f"Available bots ({len(items)}): {names}. Say '<bot> bot: <task>' to run one.",
            "tool": "bots_list",
            "activity": ActivityTag.COGNITION,
        }
    if not _EXPLICIT_BOT_RE.match(text):
        return None
    spec, remainder = registry.route_prompt(text)
    if spec is None:
        return None
    prompt = remainder or text
    out = await brain.run_bot(spec.bot_id, prompt, enqueue=False)
    return {
        "reply": str(out.get("reply") or out.get("error") or f"{spec.name} finished."),
        "tool": f"bot:{spec.bot_id}",
        "pending_proposal": out.get("pending_proposal"),
        "activity": ActivityTag.COGNITION,
    }


async def handle_v2_paths(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    """Dispatch temporal decision, backup, job queue, and explicit bot fast-paths."""
    if (hit := _handle_decisions(brain, text, low)) is not None:
        return hit
    if (hit := _handle_backup(brain, low)) is not None:
        return hit
    if (hit := _handle_jobs(brain, low)) is not None:
        return hit
    return await _handle_bots(brain, text, low)
