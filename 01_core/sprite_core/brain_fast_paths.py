from __future__ import annotations

import ast
import asyncio
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sprite_core import file_open, find_all, pc_control, spoken
from sprite_core.brain_helpers import safe_calculate
from sprite_core.brain_v2_paths import handle_v2_paths
from sprite_core.media_studio import create_video_pack
from sprite_core.models import ActivityTag, ApprovalToken, ToolProposal
from sprite_core.policy import redact_secrets
from sprite_core.system_tools import (
    USER_FOLDERS,
    build_email_compose_url,
    build_google_search_url,
    build_youtube_url,
)
from sprite_core.voice_tts import VOICE_PRESETS, resolve_voice_preset

_GITHUB_URL_IN_TEXT_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?", re.IGNORECASE)
_READONLY_MAP = {
    "whoami": "whoami",
    "hostname": "hostname",
    "nvidia-smi": "nvidia-smi",
    "ollama list": "ollama-list",
    "ipconfig": "ipconfig",
    "git status": "git-status",
    "dir": "dir",
    "ls": "ls",
    "python --version": "python-version",
}
_ORDINALS = {
    "first": 1, "1st": 1, "1": 1, "one": 1,
    "second": 2, "2nd": 2, "2": 2, "two": 2,
    "third": 3, "3rd": 3, "3": 3, "three": 3,
    "fourth": 4, "4th": 4, "4": 4, "four": 4,
    "fifth": 5, "5th": 5, "5": 5, "five": 5,
    "sixth": 6, "6th": 6, "6": 6, "seven": 7, "7th": 7, "7": 7,
    "eighth": 8, "8th": 8, "8": 8, "ninth": 9, "9th": 9, "9": 9,
    "tenth": 10, "10th": 10, "10": 10,
}
_WA_CONFIRM_YES = frozenset({"yes", "y", "yeah", "yep", "send", "send it", "ok send", "confirm", "approve", "do it", "go ahead"})
_WA_CONFIRM_NO = frozenset({"no", "n", "cancel", "stop", "never mind", "nevermind", "reject", "don't send"})
_BUILD_APP_GOAL_RE = re.compile(
    r"\b(?:build|create|make|scaffold|generate)\s+(?:an?\s+)?(?:app|web\s*app|website|site|store|shop|project|starter)\b",
    re.IGNORECASE,
)
_STANDALONE_BUILD_APP_RE = re.compile(
    r"^(?:build|create|make|scaffold|generate)\s+(?:an?\s+)?(?:app|web\s*app|website|site|store|shop|project|starter)\s+(?:for|called|named)\s+(.+)$",
    re.IGNORECASE,
)
_OPEN_KNOWN_APP_RE = re.compile(
    r"^(?:(?:can|cna|could)\s+(?:you\s+)?|please\s+)?(?:open|launch|start|find)\s+(vs\s+code|vscode|whatsapp|whatapp|notepad|calculator|calc|chrome|edge|explorer|terminal|cmd|settings|camera|paint|task\s+manager|youtube)(?:\s+(?:and\s+)?(.+))?\??$",
    re.IGNORECASE,
)
_OPEN_ANY_RE = re.compile(r"^(?:(?:can|cna|could)\s+(?:you\s+)?|please\s+)?(?:open|launch|start|find)\s+(.+?)\??$", re.IGNORECASE)
_STOP_CV_PHRASES = ("stop opencv", "close opencv", "stop cv", "close camera", "stop camera", "stop gestures", "disable gestures", "turn off gestures")
_OPEN_CV_PHRASES = (
    "open opencv", "open cv", "open opne cv", "start opencv", "use opencv", "show opencv", "open camera",
    "show camera", "start gestures", "enable gestures", "hand gestures", "gesture control",
    "hands free opencv", "hand free opencv", "hands-free opencv",
)
_CAM_VISION_PHRASES = (
    "open opencv", "open cv", "what do you see", "what am i holding", "what is this",
    "look at this", "see this", "remember what you see", "remember this",
)
_SCREEN_VISION_PHRASES = (
    "look at my screen", "what's on my screen", "whats on my screen", "read my screen", "see my screen",
    "check my screen", "describe my screen", "see what i see", "see all what i see", "what i can see",
    "what can i see", "see everything", "read all results", "list what's on screen", "which one is",
)
_PRESENCE_PHRASES = frozenset({"can you hear me", "can you here me", "hear me", "here me", "are you there", "you there", "do you hear me", "are you listening"})
_REPO_COUNT_PHRASES = ("how many repos", "how many git", "how many skills", "list repos", "repo status", "now many you have", "how many you have", "how many do you have")


def parse_tool_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            val = ast.literal_eval(raw.strip())
            return val if isinstance(val, dict) else {}
        except (ValueError, SyntaxError):
            return {}
    return {}


def format_telemetry(outcome: dict[str, Any]) -> str:
    raw = str(outcome.get("result", ""))
    try:
        data = json.loads(raw.replace("'", '"')) if raw.startswith("{") else {}
    except json.JSONDecodeError:
        return raw or "Telemetry unavailable."
    if not data:
        return raw
    return (
        f"{data.get('gpu', 'GPU')}: {data.get('vram_used_mb', 0)}/{data.get('vram_total_mb', 0)} MB VRAM "
        f"({data.get('gpu_util_pct', 0)}% util, {data.get('temp_c', 0)}°C) · "
        f"RAM {data.get('ram_used_pct', 0)}% ({data.get('ram_avail_gb', 0)} GB free) · "
        f"Disk {data.get('disk_free_gb', 0)} GB free · Online: {data.get('online')}"
    )


def _try_scaffold_project(goal: str, *, launch_vscode: bool) -> dict[str, Any] | None:
    try:
        from sprite_core.project_scaffolder import scaffold_and_open_app
    except ImportError:
        return None
    return scaffold_and_open_app(goal, base_root=None, launch_vscode=launch_vscode)


async def handle_pending_whatsapp(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    slot = brain._pending_slot
    if not slot:
        return None
    if slot.get("type") == "whatsapp_confirm":
        pid, who = slot["proposal_id"], slot["to"]
        if low in _WA_CONFIRM_YES:
            brain._pending_slot = None
            prop = next((p for p in brain.router.pending_proposals() if p.proposal_id == pid), None)
            if prop is None:
                return {"reply": "That draft is no longer pending.", "tool": "whatsapp_expired"}
            tok = ApprovalToken(
                proposal_id=pid,
                args_sha256=prop.args_sha256(),
                approver_channel="voice",
                voiceprint_verified=False,
                expires_at=datetime.now(UTC) + timedelta(seconds=30),
            )
            ran = await brain.router.execute_proposal(prop, tok)
            if ran.get("ok"):
                return {"reply": f"Sent your WhatsApp message to {who}.", "tool": "whatsapp_sent", "activity": ActivityTag.SONIC}
            return {"reply": f"Could not complete WhatsApp send to {who}: {ran}", "tool": "whatsapp_error"}
        if low in _WA_CONFIRM_NO:
            brain._pending_slot = None
            brain.router._pending_proposals.pop(pid, None)
            return {"reply": f"Cancelled the message to {who}.", "tool": "whatsapp_cancelled"}
    if slot.get("type") == "whatsapp_message":
        if low in {"cancel", "stop", "never mind", "nevermind", "no", "forget it"}:
            brain._pending_slot = None
            return {"reply": "Cancelled the WhatsApp draft.", "tool": "whatsapp_cancelled"}
        who = slot["to"]
        brain._pending_slot = None
        staged: dict[str, Any] = await brain._stage_whatsapp_send(who, text)
        return staged
    return None


async def handle_self_heal(brain: Any, low: str) -> dict[str, Any] | None:
    if brain.self_heal is None:
        return None
    if any(p in low for p in ("self heal status", "self-heal status", "healing status")):
        st = brain.self_heal.status()
        return {
            "reply": (
                f"Self-heal active. Runtime auto-heal is {'ON' if st['auto_runtime_heal'] else 'OFF'}, "
                f"auto-apply patches is {'ON' if st['auto_apply_code_patches'] else 'OFF'}, "
                f"vision diagnostics is {'ON' if st['vision_diagnostics'] else 'OFF'} "
                f"({'key ready' if st['vision_ready'] else 'no Gemini key'}). "
                f"{st['incidents_logged']} incidents logged."
            ),
            "tool": "self_heal_status",
        }
    if any(p in low for p in ("enable auto patch self heal", "turn on auto patch self heal", "turn on auto self heal")):
        brain.self_heal.configure(auto_apply_code_patches=True)
        return {
            "reply": "Autonomous verified code-patch self-healing is now ON. Patches still require backup, lint/type/compile pass, and auto-rollback on failure.",
            "tool": "self_heal_configure",
        }
    if any(p in low for p in ("disable auto patch self heal", "turn off auto patch self heal", "turn off auto self heal")):
        brain.self_heal.configure(auto_apply_code_patches=False)
        return {
            "reply": "Autonomous code-patch auto-apply is now OFF. Runtime self-healing stays ON and patches will stage for approval.",
            "tool": "self_heal_configure",
        }
    if any(p in low for p in ("vision diagnose screen", "check screen for errors", "heal yourself")):
        vis = await brain.self_heal.diagnose_with_vision()
        rec = await brain.self_heal.recover_runtime("ollama health check", context="voice")
        desc = str(vis.get("description", "")) if vis.get("ok") else str(vis.get("skipped") or vis.get("error") or "vision unavailable")
        return {
            "reply": f"Runtime check complete ({', '.join(rec.get('actions', [])) or 'healthy'}). Vision: {desc[:260]}",
            "tool": "self_heal_vision_check",
        }
    return None


async def handle_github_ingest(brain: Any, raw_text: str) -> dict[str, Any] | None:
    gh_urls = list(dict.fromkeys(_GITHUB_URL_IN_TEXT_RE.findall(raw_text)))
    if not gh_urls or brain.repo_updater is None:
        return None
    results: list[str] = []
    for url in gh_urls[:6]:
        try:
            res = brain.repo_updater.ingest_or_update(url, brain.memory.conn)
        except ValueError as exc:
            results.append(f"{url}: invalid ({exc})")
            continue
        if res.get("ok"):
            info = res.get("repo") or {}
            label = f"{info.get('owner', '')}/{info.get('repo', url)}"
            act = str(res.get("action") or info.get("action") or "indexed")
            results.append(f"{label} [{act}, {info.get('license', 'unknown')}, {info.get('sha', '')}]")
        else:
            results.append(f"{url}: failed ({res.get('error', 'error')})")
    total_r = len(brain.repo_updater.list_ingested())
    total_s = brain.skill_loader.total_count()
    return {
        "reply": f"Processed {len(gh_urls)} GitHub repo(s): " + "; ".join(results) + f". Total indexed now: {total_r} repos, {total_s} skills.",
        "tool": "repos_auto_ingest",
        "activity": ActivityTag.CODE,
    }


async def handle_opencv_gestures(brain: Any, low: str) -> dict[str, Any] | None:
    if any(k in low for k in _STOP_CV_PHRASES):
        out = await brain._run_tool("local", "opencv_gesture_stop", {}, summary="Close live OpenCV camera and release webcam", source_trust="user")
        res = parse_tool_dict(out["outcome"].get("result"))
        return {"reply": str(res.get("message") or "OpenCV camera closed."), "tool": "opencv_gesture_stop", "activity": ActivityTag.SENTRY}
    if any(k in low for k in _OPEN_CV_PHRASES) and not any(w in low for w in ("what do you see", "what is this", "what am i holding", "remember")):
        out = await brain._run_tool(
            "local",
            "opencv_gesture_start",
            {"show_window": True},
            summary="Open live CPU OpenCV camera preview and spatial hand-gesture window",
            source_trust="user",
        )
        res = parse_tool_dict(out["outcome"].get("result"))
        if res.get("ok"):
            return {"reply": str(res.get("message") or "OpenCV live camera and hand-gesture window opened."), "tool": "opencv_gesture_start", "activity": ActivityTag.SENTRY}
        return {"reply": f"Couldn't open OpenCV camera: {res or out['outcome']}", "tool": "opencv_gesture_start"}
    return None


async def handle_vision(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    if any(k in low for k in _CAM_VISION_PHRASES):
        out = await brain._run_tool("local", "vision_look_camera", {"question": text, "remember": "remember" in low}, summary="Capture webcam frame via OpenCV and describe", source_trust="user")
        res = parse_tool_dict(out["outcome"].get("result"))
        if res.get("description"):
            suffix = " Saved to memory." if res.get("remembered") else ""
            return {"reply": f"{res['description']}{suffix}", "tool": "vision_look_camera", "activity": ActivityTag.SENTRY}
        return {"reply": f"OpenCV camera couldn't see right now: {res or out['outcome']}", "tool": "vision_look_camera"}
    if any(k in low for k in _SCREEN_VISION_PHRASES):
        out = await brain._run_tool("local", "vision_look_screen", {"question": text, "remember": "remember" in low}, summary="Capture screen via mss/OpenCV and describe", source_trust="user")
        res = parse_tool_dict(out["outcome"].get("result"))
        if res.get("description"):
            suffix = " Saved to memory." if res.get("remembered") else ""
            return {"reply": f"{res['description']}{suffix}", "tool": "vision_look_screen", "activity": ActivityTag.SENTRY}
        return {"reply": f"Screen vision failed: {res or out['outcome']}", "tool": "vision_look_screen"}
    return None


def handle_theme(low: str) -> dict[str, Any] | None:
    if any(k in low for k in ("spiderman theme", "spider-man theme", "spider man theme", "spidey theme")):
        return {"reply": "Spider-Man web theme activated.", "tool": "theme_changed", "theme_change": "spiderman"}
    if any(k in low for k in ("stark theme", "iron man theme", "ironman theme")):
        return {"reply": "Stark Arc theme activated.", "tool": "theme_changed", "theme_change": "stark"}
    if any(k in low for k in ("stealth theme", "obsidian theme", "dark green theme")):
        return {"reply": "Stealth Obsidian theme activated.", "tool": "theme_changed", "theme_change": "obsidian"}
    return None


async def handle_whatsapp_search_and_pick(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    m_wa_pick = re.match(
        r"^(?:not\s+that[,\s]+|no[,\s]+|that\s+)?(?:select|pick|open|choose|try|click)?\s*(?:the\s+)?"
        r"(?:whatsapp\s+(?:result|contact)\s+)?(\d+|first|second|third|fourth|fifth|sixth|1st|2nd|3rd|4th|5th|6th|7th|8th|9th|10th)"
        r"(?:\s+(?:one|result|contact|match|chat))?(?:\s+(?:on|in)\s+what\w*)?\??$",
        low,
    )
    if m_wa_pick and (brain._last_whatsapp_contact or "whatsapp" in low or "result" in low or "contact" in low):
        idx = _ORDINALS.get(m_wa_pick.group(1), 0)
        if 1 <= idx <= 10:
            who = brain._last_whatsapp_contact
            out = await brain._run_tool("local", "whatsapp_select_result", {"index": idx, "contact": who}, summary=f"Select WhatsApp search result #{idx}" + (f" for '{who}'" if who else ""))
            res = parse_tool_dict(out["outcome"].get("result"))
            if res.get("ok"):
                return {"reply": f"Selected result #{idx}{f' for {who}' if who else ''} in WhatsApp.", "tool": "whatsapp_select", "activity": ActivityTag.SONIC}
            return {"reply": f"Couldn't select result #{idx}: {out['outcome'].get('result') or out['outcome']}", "tool": "whatsapp_select_error"}
    m_wa_search = re.match(
        r"^(?:(?:can|could)\s+(?:you\s+)?|please\s+)?(?:open\s+what\w*\s+and\s+)?(?:search|find|look\s+up|open\s+chat)\s+(?:for\s+)?(.+?)\s+(?:in|on)\s+what\w*\??$",
        text,
        re.IGNORECASE,
    ) or re.match(
        r"^(?:(?:can|could)\s+(?:you\s+)?|please\s+)?open\s+what\w*\s+and\s+(?:search|find)\s+(?:for\s+)?(.+?)\??$",
        text,
        re.IGNORECASE,
    )
    if m_wa_search:
        who = m_wa_search.group(1).strip(" .?!")
        out = await brain._run_tool("local", "whatsapp_search_desktop", {"contact": who}, summary=f"Search '{who}' in WhatsApp Desktop")
        if parse_tool_dict(out["outcome"].get("result")).get("ok"):
            brain._last_whatsapp_contact = who
            return {"reply": f"Opened WhatsApp and searched for {who}.", "tool": "whatsapp_search", "activity": ActivityTag.SONIC}
        return {"reply": f"Couldn't search WhatsApp for {who}: {out['outcome'].get('result') or out['outcome']}", "tool": "whatsapp_search_error"}
    return None


def handle_voice_switch(brain: Any, low: str) -> dict[str, Any] | None:
    if low in {"list voices", "what voices", "available voices", "voice options"}:
        names = "; ".join(m["label"] for m in VOICE_PRESETS.values())
        return {"reply": f"Available voices: {names}. Say 'change your voice to jarvis', 'male', 'female', 'ava', or 'fenrir'.", "tool": "voice_list"}
    m_voice_to = re.match(r"^(?:change|switch|set)\s+(?:your\s+|my\s+)?voice\s+(?:to|as)\s+(.+)$", low)
    if m_voice_to:
        wanted = m_voice_to.group(1).strip(" .?!")
        found = resolve_voice_preset(wanted)
        if found is None:
            return {"reply": f"I don't recognize voice '{wanted}'. Try: jarvis, male (prabhat), female (neerja), ava, or fenrir ({', '.join(VOICE_PRESETS.keys())}).", "tool": "voice_unknown"}
        pid, meta = found
        brain.voice_preset = pid
        brain.save_settings()
        return {
            "reply": f"Switched my voice to {meta['label']}. If Duplex Voice is live, toggle it off and on once to apply the new live voice.",
            "tool": "voice_changed",
            "voice_change": {"preset": pid, **meta},
            "activity": ActivityTag.SONIC,
        }
    if re.match(r"^(?:can you\s+)?(?:change|switch)\s+(?:your\s+)?voice$", low):
        order = list(VOICE_PRESETS.keys())
        next_id = order[((order.index(brain.voice_preset) if brain.voice_preset in order else 0) + 1) % len(order)]
        meta = VOICE_PRESETS[next_id]
        brain.voice_preset = next_id
        brain.save_settings()
        return {
            "reply": f"Done — switched my voice to {meta['label']}. If Duplex Voice is currently active, restart Duplex once to hear the new live voice.",
            "tool": "voice_changed",
            "voice_change": {"preset": next_id, **meta},
            "activity": ActivityTag.SONIC,
        }
    return None


async def handle_presence_clock_telemetry(brain: Any, low: str) -> dict[str, Any] | None:
    if low in _PRESENCE_PHRASES:
        return {"reply": "Yeah, I hear you loud and clear. What do you want to do?", "tool": "presence_check"}
    if low in {"what time is it", "time", "current time", "tell me the time"}:
        return {"reply": f"It's {datetime.now().strftime('%I:%M %p')}.", "tool": "clock"}
    if low in {"what date is it", "what day is today", "today's date", "date"}:
        return {"reply": f"Today is {datetime.now().strftime('%A, %B %d, %Y')}.", "tool": "clock"}
    if any(k in low for k in ("gpu status", "system status", "vram", "ram usage", "pc status", "laptop status")):
        out = await brain._run_tool("local", "system_telemetry", {"probe_network": True}, summary="Read system telemetry")
        return {"reply": format_telemetry(out["outcome"]), "tool": "system_telemetry", "activity": ActivityTag.SENTRY}
    return None


async def handle_twring(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    if low in {"twring status", "ring status", "spritering status"}:
        res = parse_tool_dict((await brain._run_tool("local", "twring_status", {}, summary="Read SpriteRing status"))["outcome"].get("result"))
        if res.get("ok"):
            return {
                "reply": (
                    f"SpriteRing is {res.get('mode')}. DND is {'on' if res.get('dnd') else 'off'}, "
                    f"{res.get('rings_last_hour')}/{res.get('max_rings_per_hour')} rings used this hour, "
                    f"{res.get('unread_replies')} unread replies, {res.get('words_count')}/{res.get('max_words')} custom words, "
                    f"and {res.get('open_call_requests')} open call requests."
                ),
                "tool": "twring_status",
                "activity": ActivityTag.SONIC,
            }
    if m_ring := re.match(r"^(?:ring|call)\s+me(?:\s+(?:about|saying|for|:))?\s+(.+)$", text, re.IGNORECASE):
        reason = m_ring.group(1).strip(" .")
        res = parse_tool_dict((await brain._run_tool("local", "twring_ring_owner", {"reason": reason}, summary=f"Ring owner: {reason[:60]}"))["outcome"].get("result"))
        return {"reply": str(res.get("message") or f"Ring held ({res.get('why')}) — saved to chat instead."), "tool": "twring_ring_owner", "activity": ActivityTag.SONIC}
    if m_tw_msg := re.match(r"^(?:twring\s+message|message\s+me)\s+(.+)$", text, re.IGNORECASE):
        await brain._run_tool("local", "twring_message_owner", {"text": m_tw_msg.group(1).strip()}, summary="Save SpriteRing message")
        return {"reply": "Saved that message in SpriteRing.", "tool": "twring_message_owner", "activity": ActivityTag.SONIC}
    return await _handle_twring_secondary(brain, text, low)


async def _handle_twring_secondary(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    if low in {"check replies", "twring replies", "any replies"}:
        res = parse_tool_dict((await brain._run_tool("local", "twring_check_replies", {"mark_read": True}, summary="Check SpriteRing replies"))["outcome"].get("result"))
        if int(res.get("count", 0)) == 0:
            return {"reply": "No unread SpriteRing replies right now.", "tool": "twring_check_replies"}
        return {"reply": f"You have {res['count']} reply: " + "; ".join(str(r.get("text", "")) for r in (res.get("replies") or [])[:3]), "tool": "twring_check_replies"}
    if m_words := re.match(r"^(?:add|remember|teach)\s+words?\s+(.+)$", text, re.IGNORECASE):
        words = [w.strip(" .") for w in re.split(r",|\band\b", m_words.group(1)) if w.strip(" .")]
        res = parse_tool_dict((await brain._run_tool("local", "twring_add_words", {"words": words}, summary=f"Add {len(words)} custom voice words"))["outcome"].get("result"))
        return {"reply": f"Got it — listening for {', '.join(res.get('added') or words)} ({res.get('words_count')}/{40} words).", "tool": "twring_add_words"}
    if low in {"call requests", "list call requests", "twring requests"}:
        items = parse_tool_dict((await brain._run_tool("local", "twring_list_requests", {}, summary="List open call requests"))["outcome"].get("result")).get("requests") or []
        if not items:
            return {"reply": "No open call requests right now.", "tool": "twring_list_requests"}
        return {"reply": f"{len(items)} open call requests: " + "; ".join(str(i.get("text", "")) for i in items[:3]), "tool": "twring_list_requests"}
    if m_req := re.match(r"^(?:log|save)\s+call\s+request\s+(.+)$", text, re.IGNORECASE):
        await brain._run_tool("local", "twring_log_request", {"text": m_req.group(1).strip()}, summary="Log call request")
        return {"reply": "Saved that call request to twring_requests.md.", "tool": "twring_log_request"}
    return None


async def handle_inventory(brain: Any, low: str) -> dict[str, Any] | None:
    if low in {"list apps", "installed apps", "what apps", "show apps"}:
        out = await brain._run_tool("local", "list_installed_apps", {"limit": 200}, summary="List installed apps")
        return {"reply": str(out["outcome"].get("result", "")), "tool": "list_installed_apps", "activity": ActivityTag.SEARCH}
    if low in {"list skills", "show skills", "what skills", "skills"}:
        skills = brain.skill_loader.tier0_index()
        total_skills = brain.skill_loader.total_count()
        repo_n = len(brain.repo_updater.list_ingested()) if brain.repo_updater else 0
        names = ", ".join(f"{s['name']} ({s['domain']})" for s in skills[:16]) or "none indexed"
        return {"reply": f"You have {repo_n} GitHub repos and {total_skills} indexed skills (loaded lazily via FTS5 so RAM stays tiny). Top skills: {names}.", "tool": "skills_list", "activity": ActivityTag.COGNITION}
    if any(k in low for k in _REPO_COUNT_PHRASES):
        repos = brain.repo_updater.list_ingested() if brain.repo_updater else []
        total_skills = brain.skill_loader.total_count()
        sample = ", ".join(str(r.get("repo", "")) for r in repos[:12])
        extra = f", plus {len(repos) - 12} more" if len(repos) > 12 else ""
        return {
            "reply": f"I currently have {len(repos)} synced GitHub repos and {total_skills} indexed skills in SQLite FTS5. Including {sample}{extra}. Ask about any topic and I'll automatically pull the matching repo skills.",
            "tool": "repos_count",
            "activity": ActivityTag.SEARCH,
        }
    return None


async def handle_engines(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    if brain.engines is None:
        return None
    if low in {"list engines", "engine status", "engines", "which repos are active", "active engines"}:
        c = brain.engines.summary_counts()
        return {
            "reply": (
                f"Engines status: {c['live_ready']} live/built-in ready, {c['searchable']} file-searchable repos, "
                f"{c['needs_setup']} need optional install/binary/GPU, {c['isolated']} license-isolated sidecars "
                f"({c['enabled']}/{c['total']} enabled). Open the Engines tab to toggle any repo ON or OFF."
            ),
            "tool": "engine_status",
            "activity": ActivityTag.SENTRY,
        }
    if low in {"list windows", "open windows", "show windows"}:
        out = await brain._run_tool("local", "engine_list_windows", {"limit": 20}, summary="List open windows")
        res = parse_tool_dict(out["outcome"].get("result"))
        if res.get("ok"):
            return {"reply": f"Open windows ({res.get('count', 0)}): {', '.join(res.get('windows', [])[:12]) or 'none'}.", "tool": "engine_list_windows", "activity": ActivityTag.SEARCH}
        return {"reply": f"Window listing unavailable: {out['outcome']}", "tool": "engine_list_windows"}
    if low in {"active window", "what window is open", "current window"}:
        out = await brain._run_tool("local", "engine_active_window", {}, summary="Read active window")
        res = parse_tool_dict(out["outcome"].get("result"))
        return {"reply": f"Active window: {str(res.get('title', '')) if res else str(out['outcome'].get('result') or '') or 'none detected'}.", "tool": "engine_active_window"}
    return await _handle_engines_extra(brain, text, low)


async def _handle_engines_extra(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    if low in {"take screenshot", "screenshot", "capture screen"}:
        out = await brain._run_tool("local", "engine_capture_screen", {}, summary="Capture screen")
        res = parse_tool_dict(out["outcome"].get("result"))
        if res.get("ok"):
            return {"reply": f"Captured {res['width']}x{res['height']} screenshot using {res['engine']} at {res['path']}.", "tool": "engine_capture_screen", "activity": ActivityTag.SENTRY}
        return {"reply": f"Screenshot failed: {out['outcome']}", "tool": "engine_capture_screen"}
    if low in {"android devices", "check phone", "adb devices", "phone connected"}:
        out = await brain._run_tool("local", "engine_adb_devices", {}, summary="Check ADB devices")
        res = parse_tool_dict(out["outcome"].get("result"))
        if res.get("ok"):
            devs = res.get("devices") or []
            return {"reply": f"Connected Android device(s): {', '.join(devs)}." if devs else "No Android devices connected via ADB right now.", "tool": "engine_adb_devices", "activity": ActivityTag.SENTRY}
        return {"reply": f"ADB check unavailable: {out['outcome']}", "tool": "engine_adb_devices"}
    if low in {"watch files", "watchdog status", "file events", "watched events"}:
        res = parse_tool_dict((await brain._run_tool("local", "engine_watch_events", {"start": True, "limit": 8}, summary="Read watchdog file events"))["outcome"].get("result"))
        if res:
            evs = res.get("events") or []
            return {"reply": f"Watchdog running ({len(evs)} recent event(s))." if res.get("running") else "Watchdog is stopped or disabled in Engines tab.", "tool": "engine_watch_events"}
    if m_focus := re.match(r"^(?:focus|switch to|bring up)\s+(?:window\s+)?(.+)$", text, re.IGNORECASE):
        target_w = m_focus.group(1).strip(" .?!")
        out = await brain._run_tool("local", "engine_focus_window", {"query": target_w}, summary=f"Focus window {target_w}")
        res = parse_tool_dict(out["outcome"].get("result"))
        return {"reply": f"Switched focus to {res['focused']}." if res.get("ok") else f"Couldn't focus '{target_w}': {out['outcome']}", "tool": "engine_focus_window"}
    if m_rs := re.match(r"^search\s+repo\s+([A-Za-z0-9_.-]+)\s+(?:for\s+)?(.+)$", text, re.IGNORECASE):
        rname, rq = m_rs.group(1).strip(), m_rs.group(2).strip(" .?!")
        out = await brain._run_tool("local", "engine_repo_search", {"repo": rname, "query": rq, "max_hits": 5}, summary=f"Search repo {rname}")
        res = parse_tool_dict(out["outcome"].get("result"))
        if not res.get("ok"):
            return {"reply": f"Repo search failed: {out['outcome']}", "tool": "engine_repo_search"}
        hits = res.get("hits") or []
        if not hits:
            return {"reply": f"No matches for '{rq}' inside {res['repo']} ({res.get('scanned', 0)} files scanned).", "tool": "engine_repo_search"}
        summary = "; ".join(f"{h['file']} ({h['snippet'][:90]})" for h in hits[:3])
        return {"reply": f"Found {len(hits)} real file match(es) in {res['repo']}: {summary}", "tool": "engine_repo_search", "activity": ActivityTag.SEARCH}
    return None


async def handle_self_dev(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    if brain.self_dev is None:
        return None
    if low in {"list edits", "edit history", "self dev history"}:
        hist = brain.self_dev.list_history()
        if not hist:
            return {"reply": "No self-edits recorded yet. Open the Self-Dev tab or say 'self edit <file> to <change>'.", "tool": "self_dev_history"}
        latest = ", ".join(f"{h['path']} ({h['status']})" for h in hist[:5])
        return {"reply": f"Recent self-edits ({len(hist)}): {latest}.", "tool": "self_dev_history"}
    if low in {"rollback last edit", "undo last edit", "undo edit"}:
        rb_prop: ToolProposal = (await brain._run_tool("local", "self_dev_rollback", {}, summary="Rollback latest self-edit from backup"))["proposal"]
        return {"reply": "Approval required before restoring the previous backup snapshot. Click Approve to rollback.", "tool": "self_dev_rollback", "pending_proposal": rb_prop.model_dump(mode="json"), "activity": ActivityTag.CODE}
    if m_code := re.match(r"^search\s+code\s+(?:for\s+)?(.+)$", text, re.IGNORECASE):
        q = m_code.group(1).strip(" .?!")
        res = (await brain._run_tool("local", "self_dev_search", {"query": q}, summary=f"Search project code for {q}"))["outcome"].get("result") or {}
        hits = res.get("hits", []) if isinstance(res, dict) else []
        if not hits:
            return {"reply": f"No code matches for '{q}'.", "tool": "self_dev_search"}
        return {"reply": f"Found {len(hits)} matching file(s): {'; '.join(str(h['file']) for h in hits[:5])}.", "tool": "self_dev_search", "activity": ActivityTag.CODE}
    if m_edit := re.match(r"^(?:self\s+edit|edit\s+file|edit)\s+([A-Za-z0-9_./\\-]+)\s+to\s+(.+)$", text, re.IGNORECASE):
        return await _draft_self_edit(brain, m_edit.group(1).strip(), m_edit.group(2).strip())
    return None


async def _draft_self_edit(brain: Any, target_path: str, goal: str) -> dict[str, Any]:
    adapter, adapter_name = brain._pick_adapter(goal)
    mkw: dict[str, Any] = {"model": brain._local_ollama_model(), "num_ctx": max(brain.num_ctx, 4096)} if adapter_name == "ollama" else {}
    try:
        drafted = await brain.self_dev.draft_patch_with_model(target_path, goal, adapter, model_kwargs=mkw)
    except Exception as exc:
        return {"reply": f"Self-dev draft failed: {redact_secrets(str(exc))}", "tool": "self_dev_error"}
    if not drafted.get("ok"):
        return {"reply": f"Could not draft edit for {target_path}: {drafted.get('error')}", "tool": "self_dev_error"}
    draft = drafted["draft"]
    sd_prop: ToolProposal = (await brain._run_tool("local", "self_dev_apply_draft", {"draft_id": draft["draft_id"], "run_verify": True}, summary=f"Self-edit {draft['path']}: {draft['summary']}"))["proposal"]
    return {
        "reply": f"Drafted patch for {draft['path']} ({draft['summary']}). Review the diff in the Approval dialog or Self-Dev tab and click Approve to backup, apply, and verify.",
        "tool": "self_dev_draft",
        "pending_proposal": sd_prop.model_dump(mode="json"),
        "activity": ActivityTag.CODE,
    }


async def handle_creator_studio(text: str, low: str) -> dict[str, Any] | None:
    m_vid = re.match(r"^(?:create|make|generate)\s+(?:a\s+)?(?:youtube\s+short|short|instagram\s+reel|reel|video)\s+(?:about|on|for)\s+(.+)$", text, re.IGNORECASE)
    if m_vid:
        topic = m_vid.group(1).strip(" .?!")
        platform = "instagram_reels" if "reel" in low or "instagram" in low else "youtube_shorts"
        script = f"Here is a fast breakdown of {topic}. We combine local AI speed with practical automation so your workflow actually ships. Save this idea and follow for the next build."
        pack = await create_video_pack(topic, script, Path(__file__).resolve().parents[2] / "data" / "media", platform=platform)
        if pack.get("ok"):
            extra = " Ready to stitch MP4 once ffmpeg is installed (winget install Gyan.FFmpeg)." if not pack.get("ffmpeg_available") else " Final MP4 rendered."
            return {
                "reply": (
                    f"Created your {platform.replace('_', ' ')} pack for '{topic}' in {pack['pack_dir']} "
                    f"with {len(pack['slides'])} vertical slides, script, hashtags, and neural voiceover.{extra} "
                    "Auto-uploading requires official YouTube Data API v3 or Meta Graph API OAuth tokens."
                ),
                "tool": "creator_studio_pack",
                "activity": ActivityTag.CODE,
            }
        return {"reply": f"Could not create video pack: {pack.get('error')}", "tool": "creator_studio_error"}
    if any(k in low for k in ("connect youtube", "post to youtube", "upload to youtube", "connect instagram", "post to instagram")):
        return {
            "reply": (
                "I can build ready-to-post Shorts/Reels packs locally (say 'create a video about <topic>') and open "
                "YouTube Studio or Instagram Creator Studio. Direct auto-posting needs your official OAuth tokens "
                "(YouTube Data API v3 client_secrets.json or Meta Graph API token) and always asks approval before publishing."
            ),
            "tool": "creator_oauth_info",
        }
    return None


async def handle_memory_and_notes(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    if m_name := re.match(r"^(?:remember\s+)?my name is\s+(.+)$", text, re.IGNORECASE):
        name = m_name.group(1).strip(" .")
        brain.memory.remember_fact("owner", "profile", "name", name)
        return {"reply": f"Got it — I'll remember your name is {name}.", "tool": "memory_remember"}
    if m_rem := re.match(r"^remember(?:\s+that)?\s+(.+)$", text, re.IGNORECASE):
        fact = m_rem.group(1).strip()
        brain.memory.remember_fact("owner", "note", f"fact_{uuid.uuid4().hex[:6]}", fact)
        return {"reply": f"Saved to memory: {redact_secrets(fact)}", "tool": "memory_remember"}
    if low in {"what do you remember", "list memories", "show memory", "memories", "recall memory"}:
        facts = brain.memory.search_facts("", user_id="owner", limit=12)
        if not facts:
            return {"reply": "Nothing saved in memory yet.", "tool": "memory_recall"}
        return {"reply": f"Stored memories ({len(facts)}): " + "; ".join(f"{f['category']}.{f['key']}: {f['value']}" for f in facts), "tool": "memory_recall"}
    if m_forget := re.match(r"^forget\s+(.+)$", text, re.IGNORECASE):
        kw = m_forget.group(1).strip()
        removed = sum(1 for h in brain.memory.search_facts(kw, user_id="owner", limit=3) if brain.memory.forget_fact("owner", str(h["category"]), str(h["key"])))
        return {"reply": f"Removed {removed} matching memory item(s) for '{kw}'.", "tool": "memory_forget"}
    if m_note := re.match(r"^(?:take a note|create note|note)[:\s]+(.+)$", text, re.IGNORECASE):
        body = m_note.group(1).strip()
        out = await brain._run_tool("local", "write_note", {"title": body[:28], "body": body}, summary="Save note")
        return {"reply": f"Saved your note. {out['outcome'].get('result', '')}", "tool": "write_note", "activity": ActivityTag.CODE}
    return None


def handle_calculator(low: str) -> dict[str, Any] | None:
    if m_pct := re.match(r"^(?:what is |calculate |calc )?(\d+(?:\.\d+)?)\s*(?:%|percent)\s+of\s+(\d+(?:\.\d+)?)$", low):
        pct, base = float(m_pct.group(1)), float(m_pct.group(2))
        return {"reply": f"{pct:g}% of {base:g} is {round((pct / 100.0) * base, 6):g}.", "tool": "calculator", "activity": ActivityTag.COGNITION}
    if m_calc := re.match(r"^(?:calculate|calc|what is|solve)\s+([0-9+\-*/().%\s×÷^]+)$", low):
        res = safe_calculate(m_calc.group(1))
        if res is not None:
            return {"reply": f"That equals {res:g}.", "tool": "calculator", "activity": ActivityTag.COGNITION}
    return None


async def handle_whatsapp_send(brain: Any, text: str) -> dict[str, Any] | None:
    if m_wa_full := re.match(
        r"^(?:open\s+what\w*\s+and\s+)?(?:text|message|msg|send\s+(?:a\s+)?(?:text|message)(?:\s+to)?|whatsapp)\s+(?:to\s+)?(.+?)\s+(?:on\s+what\w*\s+)?(?:saying|like|as|that|:)\s+(.+)$",
        text,
        re.IGNORECASE,
    ):
        staged: dict[str, Any] = await brain._stage_whatsapp_send(m_wa_full.group(1).strip(" ,."), m_wa_full.group(2).strip())
        return staged
    if m_wa_rev := re.match(r"^send\s+(.+?)\s+to\s+(.+?)\s+(?:on|in)\s+what\w*$", text, re.IGNORECASE):
        staged_rev: dict[str, Any] = await brain._stage_whatsapp_send(m_wa_rev.group(2).strip(" ,."), m_wa_rev.group(1).strip())
        return staged_rev
    if m_wa_only := re.match(
        r"^(?:open\s+what\w*\s+and\s+(?:text|message|msg|send\s+(?:a\s+)?(?:text|message))\s+(?:to\s+)?|(?:text|message|msg)\s+(?:to\s+)?(.+?)\s+on\s+what\w*$)(.+)?$",
        text,
        re.IGNORECASE,
    ):
        if who := (m_wa_only.group(1) or m_wa_only.group(2) or "").strip(" .?!"):
            await brain._run_tool("local", "open_app", {"app_name": "whatsapp"}, summary=f"Open WhatsApp to message {who}")
            brain._pending_slot = {"type": "whatsapp_message", "to": who}
            return {"reply": f"Opened WhatsApp. What message should I send to {who}?", "tool": "whatsapp_ask_message", "activity": ActivityTag.SONIC}
    return None


async def handle_web_and_email(brain: Any, text: str, low: str) -> dict[str, Any] | None:
    if m_em := re.match(r"^(?:email|mail)\s+(\S+)\s+subject\s+(.+?)\s+body\s+(.+)$", text, re.IGNORECASE):
        to, subj, body = m_em.group(1), m_em.group(2), m_em.group(3)
        provider = "outlook" if "outlook" in low else "gmail"
        await brain._run_tool("local", "open_url_action", {"url": build_email_compose_url(to, subj, body, provider=provider)}, summary=f"Open {provider} draft to {to}")
        return {"reply": f"Opened a {provider.title()} draft to {to} with subject '{subj}'. Review before sending.", "tool": f"{provider}_draft"}
    if m_play := re.match(r"^(?:play|open youtube and play|youtube play)\s+(.+?)(?:\s+on youtube)?$", text, re.IGNORECASE):
        song = m_play.group(1).strip()
        await brain._run_tool("local", "open_url_action", {"url": build_youtube_url(song)}, summary=f"Search YouTube for {song}")
        return {"reply": f"Opening YouTube for '{song}'.", "tool": "youtube_play", "activity": ActivityTag.SONIC}
    if m_search := re.match(r"^(?:search google for|google|search for|search)\s+(.+)$", text, re.IGNORECASE):
        q = m_search.group(1).strip()
        await brain._run_tool("local", "open_url_action", {"url": build_google_search_url(q)}, summary=f"Search Google for {q}")
        return {"reply": f"Searching Google for '{q}'.", "tool": "web_search", "activity": ActivityTag.SEARCH}
    return None


async def handle_terminal(brain: Any, text: str) -> dict[str, Any] | None:
    m_term = re.match(r"^(?:run terminal|terminal|run command|exec)\s+(.+)$", text, re.IGNORECASE)
    if not m_term:
        return None
    cmd = m_term.group(1).strip()
    if ro_key := _READONLY_MAP.get(cmd.lower()):
        out = await brain._run_tool("local", "safe_terminal_read", {"cmd_key": ro_key}, summary=f"Read-only: {cmd}")
        return {"reply": str(out["outcome"].get("result", "")), "tool": "safe_terminal_read", "activity": ActivityTag.CODE}
    term_prop: ToolProposal = (await brain._run_tool("local", "run_approved_terminal", {"command_line": cmd}, summary=f"Execute terminal command: {cmd}"))["proposal"]
    return {
        "reply": f"Approval required before running `{cmd}`. Check the Approval dialog and choose Approve or Reject.",
        "tool": "run_approved_terminal",
        "pending_proposal": term_prop.model_dump(mode="json"),
        "activity": ActivityTag.CODE,
    }


async def handle_open_app_or_folder(brain: Any, text: str) -> dict[str, Any] | None:
    if m_open := _OPEN_KNOWN_APP_RE.match(text):
        app_tok, extra_goal = m_open.group(1).strip(), (m_open.group(2) or "").strip()
        out = await brain._run_tool("local", "open_app", {"app_name": app_tok}, summary=f"Open app {app_tok}")
        parsed = parse_tool_dict(str(out["outcome"].get("result", "")))
        if bool(out["outcome"].get("ok")) and parsed.get("ok"):
            launched = parsed.get("launched") or app_tok
            if not extra_goal:
                return {"reply": f"Opening {launched}.", "tool": "open_app", "activity": ActivityTag.NONE}
            if re.fullmatch(r"vs\s+code|vscode", app_tok, re.IGNORECASE) and _BUILD_APP_GOAL_RE.search(extra_goal):
                # open_app already launched VS Code; avoid double-launching during compound command/tests
                sc = _try_scaffold_project(extra_goal, launch_vscode=False)
                if sc and sc.get("ok"):
                    return {"reply": f"Opened {launched} and scaffolded {sc['template']} starter for '{extra_goal}' at {sc['project_dir']} ({len(sc['files'])} files).", "tool": "open_app", "activity": ActivityTag.CODE}
                if sc and not sc.get("ok"):
                    return {"reply": f"Opened {launched}, but couldn't scaffold '{extra_goal}': {sc.get('error') or 'unknown error'}.", "tool": "open_app", "activity": ActivityTag.CODE}
            return {"reply": f"Opened {launched}. I can't write full multi-file apps straight inside VS Code automatically yet, so open your project folder there or ask me here to generate the starter files for '{extra_goal}'.", "tool": "open_app", "activity": ActivityTag.CODE}
    if _STANDALONE_BUILD_APP_RE.match(text):
        return handle_standalone_scaffold(text)
    if m_open_any := _OPEN_ANY_RE.match(text):
        return await _open_any_target(brain, m_open_any.group(1).strip(" .?!"))
    return None


def handle_standalone_scaffold(text: str) -> dict[str, Any]:
    sc = _try_scaffold_project(text, launch_vscode=True)
    if sc is None:
        return {"reply": "Project scaffolder module is not available yet.", "tool": "project_scaffold_unavailable"}
    if sc.get("ok"):
        vs_note = " Opened in VS Code." if sc.get("opened_vscode") else " VS Code binary not found; open the folder manually."
        return {
            "reply": f"Created {sc['template']} starter project at {sc['project_dir']} with {len(sc['files'])} file(s).{vs_note}",
            "tool": "project_scaffold",
            "activity": ActivityTag.CODE,
        }
    return {"reply": f"Couldn't scaffold project: {sc.get('error') or 'unknown error'}.", "tool": "project_scaffold_error"}


async def _open_any_target(brain: Any, target: str) -> dict[str, Any]:
    if target.lower() in USER_FOLDERS:
        out = await brain._run_tool("local", "open_folder", {"folder_name": target.lower()}, summary=f"Open folder {target}")
        return {"reply": f"Opened {target} folder." if out["outcome"].get("ok") else str(out["outcome"]), "tool": "open_folder"}
    out = await brain._run_tool("local", "open_app", {"app_name": target}, summary=f"Open app {target}")
    raw_res = str(out["outcome"].get("result", ""))
    parsed = parse_tool_dict(raw_res)
    if bool(out["outcome"].get("ok")) and parsed.get("ok"):
        return {"reply": f"Opening {parsed.get('launched') or target}.", "tool": "open_app", "activity": ActivityTag.NONE}
    return {"reply": f"I couldn't find '{target}' installed locally ({raw_res}). Say 'list apps' to see detected apps.", "tool": "open_app"}


async def handle_file_search(low: str) -> dict[str, Any] | None:
    from sprite_core import laptop_search

    asked = laptop_search.ASK.match(low)
    if not asked:
        return None
    hits = await asyncio.to_thread(laptop_search.search, asked.group(1))
    reply = "Found:\n" + "\n".join(hits) if hits else "I found no file with that name."
    return {"reply": reply, "tool": "file_search"}


async def dispatch_fast_path(brain: Any, raw_text: str) -> dict[str, Any] | None:
    text = brain._strip_wake(raw_text)
    low = text.lower().rstrip("?.! ").strip()
    low = spoken.clean(low)
    async_handlers = (
        lambda: handle_pending_whatsapp(brain, text, low),
        lambda: pc_control.handle(brain, low),
        lambda: find_all.handle(brain, low),
        lambda: file_open.handle(brain, low),
        lambda: handle_file_search(low),
        lambda: handle_self_heal(brain, low),
        lambda: handle_github_ingest(brain, raw_text),
        lambda: handle_opencv_gestures(brain, low),
        lambda: handle_vision(brain, text, low),
    )
    for call in async_handlers:
        if (hit := await call()) is not None:
            return hit
    if (hit := handle_theme(low)) is not None:
        return hit
    if (hit := await handle_whatsapp_search_and_pick(brain, text, low)) is not None:
        return hit
    if (hit := handle_voice_switch(brain, low)) is not None:
        return hit
    mid_handlers = (
        lambda: handle_presence_clock_telemetry(brain, low),
        lambda: handle_twring(brain, text, low),
        lambda: handle_inventory(brain, low),
        lambda: handle_engines(brain, text, low),
        lambda: handle_self_dev(brain, text, low),
        lambda: handle_creator_studio(text, low),
        lambda: handle_v2_paths(brain, text, low),
        lambda: handle_memory_and_notes(brain, text, low),
    )
    for call in mid_handlers:
        if (hit := await call()) is not None:
            return hit
    if (hit := handle_calculator(low)) is not None:
        return hit
    tail_handlers = (
        lambda: handle_whatsapp_send(brain, text),
        lambda: handle_web_and_email(brain, text, low),
        lambda: handle_terminal(brain, text),
        lambda: handle_open_app_or_folder(brain, text),
    )
    for call in tail_handlers:
        if (hit := await call()) is not None:
            return hit
    return None
