"""Least-privilege registry, prompt router, and compact system-prompt builder for bots."""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sprite_core.bots.base import BotSpec
from sprite_core.bots.specs import CORE_BOT_SPECS

_MAX_BASE_CONTEXT_CHARS = 1200


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _build_prefix_patterns(bot_ids: tuple[str, ...]) -> list[tuple[str, re.Pattern[str]]]:
    joined = "|".join(re.escape(bot_id) for bot_id in sorted(bot_ids, key=len, reverse=True))
    return [
        (
            "ask_prefix",
            re.compile(
                rf"^\s*(?:ask|use|tell)\s+(?P<id>{joined})\s+bot(?:\s+to\b|\s*[:,-]\s*|\s+)(?P<rest>.*)$",
                re.IGNORECASE | re.DOTALL,
            ),
        ),
        (
            "direct_prefix",
            re.compile(
                rf"^\s*(?P<id>{joined})\s+bot(?:\s*[:,-]\s*|\s+|$)(?P<rest>.*)$",
                re.IGNORECASE | re.DOTALL,
            ),
        ),
        (
            "at_mention",
            re.compile(
                rf"^\s*@(?P<id>{joined})(?:\s*[:,-]\s*|\s+|$)(?P<rest>.*)$",
                re.IGNORECASE | re.DOTALL,
            ),
        ),
    ]


class BotRegistry:
    """Declarative least-privilege bot registry with zero extra model instances."""

    def __init__(
        self,
        specs: tuple[BotSpec, ...] | None = None,
        *,
        state_path: Path | str | None = None,
    ) -> None:
        chosen = CORE_BOT_SPECS if specs is None else specs
        self._specs: dict[str, BotSpec] = {spec.bot_id.lower(): spec for spec in chosen}
        self._order: tuple[str, ...] = tuple(spec.bot_id.lower() for spec in chosen)
        self._prefixes = _build_prefix_patterns(self._order)
        self._keyword_rules: list[tuple[BotSpec, tuple[re.Pattern[str], ...]]] = [
            (
                spec,
                tuple(
                    re.compile(rf"(?<!\w){re.escape(kw)}(?!\w)", re.IGNORECASE)
                    for kw in spec.routing_keywords
                ),
            )
            for spec in chosen
        ]
        self._state_path = Path(state_path) if state_path is not None else None
        self._lock = threading.RLock()
        self._usage: dict[str, dict[str, Any]] = self._load_usage()

    def _load_usage(self) -> dict[str, dict[str, Any]]:
        if self._state_path is None or not self._state_path.exists():
            return {}
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        cleaned: dict[str, dict[str, Any]] = {}
        for bot_id, entry in raw.items():
            if isinstance(bot_id, str) and isinstance(entry, dict):
                count = entry.get("runs_count", 0)
                last_used = entry.get("last_used_at")
                cleaned[bot_id.lower()] = {
                    "runs_count": int(count) if isinstance(count, int) and count >= 0 else 0,
                    "last_used_at": last_used if isinstance(last_used, str) else None,
                }
        return cleaned

    def _save_usage_locked(self) -> None:
        if self._state_path is None:
            return
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(self._state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(self._usage, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self._state_path)

    def get(self, bot_id: str) -> BotSpec | None:
        return self._specs.get(bot_id.strip().lower())

    def list_bots(self) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for bot_id in self._order:
                spec = self._specs[bot_id]
                stats = self._usage.get(bot_id, {})
                out.append(
                    spec.to_public_dict(
                        last_used_at=stats.get("last_used_at"),
                        runs_count=int(stats.get("runs_count", 0)),
                    )
                )
            return out

    def can_use_tool(self, bot_id: str, tool_name: str) -> bool:
        spec = self.get(bot_id)
        if spec is None:
            return False
        return spec.can_use_tool(tool_name)

    def classify_bot(self, text: str) -> BotSpec | None:
        cleaned = text.strip()
        if not cleaned:
            return None
        best_spec: BotSpec | None = None
        best_score = 0
        for spec, patterns in self._keyword_rules:
            score = sum(1 for pat in patterns if pat.search(cleaned))
            if score > best_score:
                best_score = score
                best_spec = spec
        return best_spec

    def route_prompt(self, text: str) -> tuple[BotSpec | None, str]:
        cleaned = text.strip()
        if not cleaned:
            return None, ""
        for _name, pattern in self._prefixes:
            match = pattern.match(cleaned)
            if match is not None:
                bot_id = match.group("id").lower()
                spec = self._specs.get(bot_id)
                if spec is not None:
                    return spec, match.group("rest").strip()
        return self.classify_bot(cleaned), cleaned

    def record_run(self, bot_id: str) -> None:
        key = bot_id.strip().lower()
        if key not in self._specs:
            raise KeyError(f"unknown_bot:{bot_id}")
        with self._lock:
            entry = self._usage.get(key, {"runs_count": 0, "last_used_at": None})
            entry["runs_count"] = int(entry.get("runs_count", 0)) + 1
            entry["last_used_at"] = _utc_now()
            self._usage[key] = entry
            self._save_usage_locked()

    def build_system_prompt(self, bot_id: str, base_context: str = "") -> str:
        spec = self.get(bot_id)
        if spec is None:
            raise KeyError(f"unknown_bot:{bot_id}")
        tools_csv = ", ".join(spec.allowed_tools)
        confirm_rule = (
            "Require explicit user confirmation before side effects."
            if spec.requires_confirm
            else "Keep actions scoped, read-only where possible, and verifiable."
        )
        trust_rule = (
            " Tag repo excerpts as untrusted_repo."
            if spec.bot_id == "research"
            else ""
        )
        lines = [
            f"You are {spec.name} ({spec.bot_id}, memory_scope={spec.memory_scope}).",
            spec.role_instruction,
            f"Allowed tools ONLY: {tools_csv}. Refuse any tool outside this list.",
            f"Safety: {confirm_rule}{trust_rule}",
        ]
        ctx = base_context.strip()
        if ctx:
            clipped = ctx[:_MAX_BASE_CONTEXT_CHARS]
            lines.append(f"Context: {clipped}")
        return "\n".join(lines)
