"""SpriteRing — Sprite-native phone-ring, owner messaging, approval-timer & Twring MCP bridge.

Clean Apache-2.0 Python implementation inspired by saasagelabs/twring's Apache-2.0 connector
and skill contracts (zero AGPL gateway/relay code copied).

Supports TWO modes seamlessly:
1. Remote Twring MCP (`https://api.twring.com/mcp`) via Streamable HTTP JSON-RPC when
   `TWRING_TOKEN` is stored encrypted in the DPAPI vault (or env).
2. Local offline SpriteRing engine (always available, 0 cloud deps):
   - `ring_owner(reason)` with 140-char spoken-sentence cap, 6 rings/hour limit, and DND gate
   - `message_owner(text, files)` persistent owner inbox (max 5 files, <=10 MB each)
   - `check_replies()` / `add_owner_reply(text)`
   - `add_words(words)` custom speech-recognition vocabulary (max 40 words x 50 chars)
   - `log_call_request(text)` / `list_call_requests()` / `complete_call_request(req_id, note)`
     persisted to `data/twring_requests.md` (all secrets redacted)
   - `schedule_approval_ring(proposal_id, reason, delay_s=60)` cancelable timer — timeout
     NEVER approves an action; it only rings once to notify the owner.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from sprite_core.policy import redact_secrets

_LOG = logging.getLogger(__name__)

DEFAULT_TWRING_MCP_URL = "https://api.twring.com/mcp"
MAX_RING_CHARS = 140
MAX_RINGS_PER_HOUR = 6
MAX_WORDS = 40
MAX_WORD_LEN = 50
MAX_FILES_PER_MSG = 5
MAX_FILE_BYTES = 10 * 1024 * 1024
APPROVAL_RING_DELAY_S = 60.0

_TAG_RE = re.compile(r"<[^>]+>|⟪[^⟫]*⟫")
_URL_RE = re.compile(r"https?://\S+")
_MD_RE = re.compile(r"[`*_#>~]+")


def sanitize_ring_text(raw: str, max_chars: int = MAX_RING_CHARS) -> str:
    """Clean markdown, tags, and URLs so a ring reason reads cleanly aloud (<=140 chars)."""
    text = redact_secrets(raw)
    text = _TAG_RE.sub(" ", text)
    text = _URL_RE.sub("", text)
    text = _MD_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_chars:
        return text
    clipped = text[: max_chars - 1].rsplit(" ", 1)[0].strip()
    return (clipped or text[: max_chars - 1]) + "…"


def _validate_mcp_url(url: str) -> str:
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme == "https" and host:
        return url.strip()
    if scheme == "http" and host in {"127.0.0.1", "localhost", "::1"}:
        return url.strip()
    raise ValueError("Twring MCP URL must use HTTPS (or loopback HTTP for local testing)")


class SpriteRing:
    """Unified local + remote Twring MCP engine for S.P.R.I.T.E."""

    def __init__(
        self,
        data_dir: Path,
        *,
        token_provider: Callable[[], str | None] | None = None,
        mcp_url: str = DEFAULT_TWRING_MCP_URL,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.state_path = data_dir / "twring_state.json"
        self.requests_md_path = data_dir / "twring_requests.md"
        self.token_provider = token_provider
        self.mcp_url = _validate_mcp_url(mcp_url)
        self.on_event = on_event
        self._approval_timers: dict[str, asyncio.Task[None]] = {}
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def _remote_token(self) -> str | None:
        if self.token_provider is None:
            return None
        tok = self.token_provider()
        return tok.strip() if tok and tok.strip() else None

    def _load(self) -> dict[str, Any]:
        default: dict[str, Any] = {
            "dnd": False,
            "rings": [],
            "messages": [],
            "replies": [],
            "words": [],
            "requests": [],
        }
        if not self.state_path.is_file():
            return default
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key, val in default.items():
                    if not isinstance(raw.get(key), type(val)):
                        raw[key] = val
                return raw
        except (OSError, json.JSONDecodeError):
            return default
        return default

    def _save(self, state: dict[str, Any]) -> None:
        state["rings"] = list(state.get("rings", []))[-60:]
        state["messages"] = list(state.get("messages", []))[-100:]
        state["replies"] = list(state.get("replies", []))[-100:]
        state["requests"] = list(state.get("requests", []))[-100:]
        self.state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        self._sync_requests_md(state.get("requests", []))

    def _sync_requests_md(self, requests_list: list[dict[str, Any]]) -> None:
        lines = ["# S.P.R.I.T.E. Call Requests (twring-requests.md)", ""]
        if not requests_list:
            lines.append("_No call requests logged yet._")
        else:
            for item in requests_list:
                mark = "x" if item.get("done") else " "
                note = f" — {item['note']}" if item.get("note") else ""
                lines.append(f"- [{mark}] `{item['id']}` ({item['created_at']}): {item['text']}{note}")
        self.requests_md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _emit(self, event_name: str, payload: dict[str, Any]) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event_name, payload)
        except Exception as exc:
            _LOG.debug("twring event callback skipped: %s", exc)

    def _rings_last_hour(self, state: dict[str, Any]) -> int:
        cutoff = time.time() - 3600.0
        return sum(1 for r in state.get("rings", []) if float(r.get("epoch", 0.0)) >= cutoff)

    async def _remote_mcp_call(self, method: str, params: dict[str, Any] | None = None, *, timeout_s: float = 15.0) -> dict[str, Any]:
        token = self._remote_token()
        if not token:
            return {"ok": False, "error": "twring_token_not_configured"}
        payload = {"jsonrpc": "2.0", "id": uuid.uuid4().hex[:8], "method": method, "params": params or {}}
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.post(self.mcp_url, json=payload, headers=headers)
            if resp.status_code in (401, 403):
                return {"ok": False, "status_code": resp.status_code, "error": "twring_auth_required"}
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict) and data.get("error"):
                return {"ok": False, "error": redact_secrets(str(data["error"]))}
            return {"ok": True, "result": data.get("result") if isinstance(data, dict) else data}
        except Exception as exc:
            safe = redact_secrets(str(exc).replace(token, "[REDACTED]")[:240])
            return {"ok": False, "error": safe}

    async def probe_remote(self) -> dict[str, Any]:
        """Probe remote https://api.twring.com/mcp connectivity without leaking tokens."""
        has_tok = bool(self._remote_token())
        if not has_tok:
            try:
                async with httpx.AsyncClient(timeout=6.0) as client:
                    resp = await client.post(
                        self.mcp_url,
                        json={"jsonrpc": "2.0", "id": "probe", "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "sprite-ring", "version": "0.1.0"}}},
                        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
                    )
                return {
                    "ok": True,
                    "url": self.mcp_url,
                    "reachable": True,
                    "http_status": resp.status_code,
                    "token_configured": False,
                    "note": "Auth required for full remote MCP — save TWRING_TOKEN in vault when ready.",
                }
            except Exception as exc:
                return {"ok": False, "url": self.mcp_url, "reachable": False, "token_configured": False, "error": redact_secrets(str(exc)[:180])}
        res = await self._remote_mcp_call("tools/list")
        return {"ok": bool(res.get("ok")), "url": self.mcp_url, "token_configured": True, "detail": res}

    def status(self) -> dict[str, Any]:
        state = self._load()
        recent = self._rings_last_hour(state)
        unread = sum(1 for rep in state.get("replies", []) if not rep.get("read"))
        open_reqs = sum(1 for req in state.get("requests", []) if not req.get("done"))
        can_ring = (not state["dnd"]) and recent < MAX_RINGS_PER_HOUR
        return {
            "ok": True,
            "mode": "remote_plus_local" if self._remote_token() else "local_only",
            "remote_url": self.mcp_url,
            "remote_token_configured": bool(self._remote_token()),
            "dnd": bool(state["dnd"]),
            "can_ring_now": can_ring,
            "rings_last_hour": recent,
            "max_rings_per_hour": MAX_RINGS_PER_HOUR,
            "unread_replies": unread,
            "words_count": len(state.get("words", [])),
            "max_words": MAX_WORDS,
            "words": list(state.get("words", [])),
            "open_call_requests": open_reqs,
            "active_approval_timers": len(self._approval_timers),
            "requests_md_path": str(self.requests_md_path),
        }

    def set_dnd(self, enabled: bool) -> dict[str, Any]:
        state = self._load()
        state["dnd"] = bool(enabled)
        self._save(state)
        return {"ok": True, "dnd": bool(enabled), "message": f"SpriteRing Do Not Disturb {'ON' if enabled else 'OFF'}."}

    async def ring_owner(self, reason: str, *, wait: bool = False) -> dict[str, Any]:
        """Ring the owner (remote Twring MCP if token set, else local rate-limited HUD ring)."""
        clean_reason = sanitize_ring_text(reason)
        if not clean_reason:
            return {"ok": False, "error": "empty_ring_reason"}

        state = self._load()
        recent = self._rings_last_hour(state)
        if state["dnd"]:
            self.message_owner(f"[Ring held — DND ON] {clean_reason}")
            return {"ok": False, "delivered": "chat", "ring": "refused", "why": "dnd_enabled", "reason": clean_reason}
        if recent >= MAX_RINGS_PER_HOUR:
            self.message_owner(f"[Ring held — 6/hr cap] {clean_reason}")
            return {"ok": False, "delivered": "chat", "ring": "refused", "why": "rate_limit_6_per_hour", "reason": clean_reason}

        remote_outcome: dict[str, Any] | None = None
        if self._remote_token():
            remote_outcome = await self._remote_mcp_call(
                "tools/call",
                {"name": "ring_me", "arguments": {"reason": clean_reason}},
            )

        record = {
            "id": f"ring-{uuid.uuid4().hex[:8]}",
            "reason": clean_reason,
            "wait": bool(wait),
            "epoch": time.time(),
            "created_at": datetime.now(UTC).isoformat(),
            "channel": "remote_and_local" if (remote_outcome and remote_outcome.get("ok")) else "local_hud",
        }
        state["rings"].append(record)
        self._save(state)
        self._emit("twring_ring", record)
        return {
            "ok": True,
            "delivered": "ring",
            **record,
            "rings_last_hour": recent + 1,
            "remote": remote_outcome,
            "message": f"Ringing you now: {clean_reason}",
        }

    def message_owner(self, text: str, *, files: list[str] | None = None) -> dict[str, Any]:
        """Store an owner chat message (max 5 files, <=10 MB each, secrets redacted)."""
        clean_text = redact_secrets(text.strip())
        raw_files = [str(f).strip() for f in (files or []) if str(f).strip()]
        if not clean_text and not raw_files:
            return {"ok": False, "error": "empty_message"}
        if len(raw_files) > MAX_FILES_PER_MSG:
            return {"ok": False, "error": f"too_many_files:max_{MAX_FILES_PER_MSG}"}
        validated_files: list[str] = []
        for fpath in raw_files:
            if fpath.lower().startswith("https://"):
                validated_files.append(fpath)
                continue
            p = Path(fpath)
            if p.is_file() and p.stat().st_size <= MAX_FILE_BYTES:
                validated_files.append(str(p))
            else:
                return {"ok": False, "error": f"invalid_or_oversized_file:{p.name}"}

        state = self._load()
        entry = {
            "id": f"msg-{uuid.uuid4().hex[:8]}",
            "text": clean_text,
            "files": validated_files,
            "created_at": datetime.now(UTC).isoformat(),
        }
        state["messages"].append(entry)
        self._save(state)
        self._emit("twring_message", entry)
        return {"ok": True, **entry}

    def add_owner_reply(self, text: str) -> dict[str, Any]:
        clean = redact_secrets(text.strip())
        if not clean:
            return {"ok": False, "error": "empty_reply"}
        state = self._load()
        entry = {"id": f"rep-{uuid.uuid4().hex[:8]}", "text": clean, "read": False, "created_at": datetime.now(UTC).isoformat()}
        state["replies"].append(entry)
        self._save(state)
        return {"ok": True, **entry}

    async def check_replies(self, *, mark_read: bool = True) -> dict[str, Any]:
        remote_res = None
        if self._remote_token():
            remote_res = await self._remote_mcp_call("tools/call", {"name": "check_replies", "arguments": {}})
        state = self._load()
        unread = [r for r in state.get("replies", []) if not r.get("read")]
        if mark_read and unread:
            for r in state["replies"]:
                r["read"] = True
            self._save(state)
        return {"ok": True, "count": len(unread), "replies": unread, "remote": remote_res}

    def add_words(self, words: list[str]) -> dict[str, Any]:
        """Teach Sprite custom names/terms for better voice recognition (max 40 x 50 chars)."""
        state = self._load()
        existing: list[str] = list(state.get("words", []))
        low_existing = {w.lower() for w in existing}
        added: list[str] = []
        not_added: list[str] = []
        for raw in words:
            cleaned = re.sub(r"\s+", " ", redact_secrets(str(raw))).strip()
            if not cleaned:
                continue
            if len(cleaned) > MAX_WORD_LEN:
                cleaned = cleaned[:MAX_WORD_LEN].strip()
            if cleaned.lower() in low_existing:
                continue
            if len(existing) >= MAX_WORDS:
                not_added.append(cleaned)
                continue
            existing.append(cleaned)
            low_existing.add(cleaned.lower())
            added.append(cleaned)
        state["words"] = existing
        self._save(state)
        return {"ok": True, "added": added, "not_added": not_added, "words_count": len(existing), "words": existing}

    def log_call_request(self, text: str) -> dict[str, Any]:
        clean = redact_secrets(text.strip())
        if not clean:
            return {"ok": False, "error": "empty_request"}
        state = self._load()
        entry = {
            "id": f"req-{uuid.uuid4().hex[:6]}",
            "text": clean,
            "done": False,
            "note": "",
            "created_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        }
        state["requests"].append(entry)
        self._save(state)
        return {"ok": True, **entry, "requests_md_path": str(self.requests_md_path)}

    def list_call_requests(self, *, include_done: bool = False) -> dict[str, Any]:
        state = self._load()
        items = state.get("requests", []) if include_done else [r for r in state.get("requests", []) if not r.get("done")]
        return {"ok": True, "count": len(items), "requests": items, "requests_md_path": str(self.requests_md_path)}

    def complete_call_request(self, req_id: str, note: str = "") -> dict[str, Any]:
        state = self._load()
        for item in state.get("requests", []):
            if item.get("id") == req_id:
                item["done"] = True
                item["note"] = redact_secrets(note.strip())
                self._save(state)
                return {"ok": True, "request": item}
        return {"ok": False, "error": f"request_not_found:{req_id}"}

    def schedule_approval_ring(
        self,
        proposal_id: str,
        reason: str,
        *,
        delay_s: float = APPROVAL_RING_DELAY_S,
    ) -> None:
        """60-second approval escalation: if unanswered, rings once (timeout is NEVER approval)."""
        self.cancel_approval_ring(proposal_id)

        async def _timer() -> None:
            try:
                await asyncio.sleep(max(0.05, delay_s))
                await self.ring_owner(f"Waiting on your approval: {reason}")
            except asyncio.CancelledError:
                return
            finally:
                self._approval_timers.pop(proposal_id, None)

        self._approval_timers[proposal_id] = asyncio.create_task(_timer())

    def cancel_approval_ring(self, proposal_id: str) -> bool:
        task = self._approval_timers.pop(proposal_id, None)
        if task is not None and not task.done():
            task.cancel()
            return True
        return False
