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
_WINAI_STATUS_PHRASES = frozenset({"zero trust status", "zero-trust status", "winai status", "security status"})
_WINAI_AUDIT_PHRASES = frozenset({"verify audit", "check audit chain"})
_WINAI_FORGE_PHRASES = frozenset({"forge sample skills"})
_WINAI_PWA_PHRASES = frozenset({"open mobile pwa", "open pwa"})
_WINAI_QUARANTINE_RE = re.compile(r"^quarantine\s*:\s*(.+)$", re.IGNORECASE | re.DOTALL)
_WINAI_KG_ADD_RE = re.compile(r"^kg\s+remember\s+([^|]+)\|([^|]+)\|(.+)$", re.IGNORECASE)
_WINAI_KG_AS_OF_RE = re.compile(r"^as\s+of\s+(\S+)\s+(.+)$", re.IGNORECASE)
_WINAI_RAG_RE = re.compile(r"^hybrid\s+search\s+(.+)$", re.IGNORECASE)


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


def _guess_quarantine_source(payload: str) -> str:
    low = payload.lower()
    if "from:" in low or "subject:" in low:
        return "email"
    if "<" in payload and ">" in payload:
        return "web_dom"
    return "comms"


def _handle_winai_data(winai: Any, text: str) -> dict[str, Any] | None:
    if m_q := _WINAI_QUARANTINE_RE.match(text):
        payload = m_q.group(1).strip()
        res = winai.quarantine_text(_guess_quarantine_source(payload), payload)
        flags = ", ".join(res.get("injection_flags") or []) or "none"
        return {
            "reply": f"Quarantined ({res['taint']}). Flags: {flags}. Blocked sinks: {', '.join(res.get('blocked_sinks') or []) or 'none'}.",
            "tool": "winai_quarantine",
            "activity": ActivityTag.SENTRY,
        }
    if m_kg := _WINAI_KG_ADD_RE.match(text):
        subj, pred, obj = m_kg.group(1).strip(), m_kg.group(2).strip(), m_kg.group(3).strip()
        fact = winai.assert_kg_fact(subj, pred, obj)
        return {
            "reply": f"KG recorded: {fact['subject']} | {fact['predicate']} | {fact['object']}.",
            "tool": "winai_kg_assert",
            "activity": ActivityTag.COGNITION,
        }
    if m_as := _WINAI_KG_AS_OF_RE.match(text):
        iso_ts, subj = m_as.group(1).strip(), m_as.group(2).strip(" .?!")
        try:
            facts = winai.query_kg_as_of(subject=subj, valid_at=iso_ts)
        except ValueError:
            return {"reply": f"Invalid ISO timestamp '{iso_ts}' for bi-temporal query.", "tool": "winai_kg_query"}
        if not facts:
            return {"reply": f"No KG facts for '{subj}' as of {iso_ts}.", "tool": "winai_kg_query"}
        summary = "; ".join(f"{f['predicate']}={f['object']}" for f in facts[:4])
        return {"reply": f"KG as of {iso_ts} for {subj}: {summary}.", "tool": "winai_kg_query", "activity": ActivityTag.COGNITION}
    if m_rag := _WINAI_RAG_RE.match(text):
        query = m_rag.group(1).strip(" .?!")
        hits = winai.rag_search(query, limit=5)
        if not hits:
            return {"reply": f"No hybrid RAG hits for '{query}'.", "tool": "winai_rag_search"}
        summary = "; ".join(f"{h['chunk']['source']}: {h['chunk']['text'][:80]}" for h in hits[:3])
        return {"reply": f"Hybrid RRF hits ({len(hits)}): {summary}.", "tool": "winai_rag_search", "activity": ActivityTag.SEARCH}
    return None


def _handle_winai(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    winai = getattr(brain, "winai", None)
    if winai is None:
        return None
    if low in _WINAI_PWA_PHRASES:
        msg = "Mobile PWA ready at http://127.0.0.1:8000/pwa/ (WinAI-OS Control Plane)." if (winai.pwa_dir / "index.html").is_file() else "WinAI-OS Mobile PWA assets are unavailable."
        return {"reply": msg, "tool": "winai_open_pwa", "activity": ActivityTag.SENTRY}
    if not getattr(winai, "available", False):
        return None
    if low in _WINAI_STATUS_PHRASES:
        st = winai.status()
        chain = "VALID" if st["audit_chain_valid"] else "TAMPERED"
        return {
            "reply": (
                f"Zero-Trust epoch {st['kill_epoch']} ({'KILLED' if st['killed'] else 'ACTIVE'}), "
                f"audit {chain} ({st['audit_count']} entries), KG {st['kg_facts_count']} facts, "
                f"RAG {st['rag_chunks_count']} chunks, skills {st['approved_skills_count']} approved."
            ),
            "tool": "winai_status",
            "activity": ActivityTag.SENTRY,
        }
    if low in _WINAI_AUDIT_PHRASES:
        ok, count, reason = winai.verify_audit()
        state = "VALID" if ok else f"TAMPERED ({reason})"
        return {"reply": f"Audit hash-chain is {state} across {count} entries.", "tool": "winai_verify_audit", "activity": ActivityTag.SENTRY}
    if low in _WINAI_FORGE_PHRASES:
        forged = winai.forge_samples(approved_by="owner")
        names = ", ".join(str(s["skill_id"]) for s in forged)
        return {"reply": f"Forged and approved {len(forged)} sample skill(s): {names}.", "tool": "winai_forge_samples", "activity": ActivityTag.CODE}
    return _handle_winai_data(winai, text)


async def handle_v2_paths(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    """Dispatch temporal decision, backup, job queue, winai, and explicit bot fast-paths."""
    if (hit := _handle_winai(brain, text, low)) is not None:
        return hit
    if (hit := _handle_decisions(brain, text, low)) is not None:
        return hit
    if (hit := _handle_backup(brain, low)) is not None:
        return hit
    if (hit := _handle_jobs(brain, low)) is not None:
        return hit
    return await _handle_bots(brain, text, low)
