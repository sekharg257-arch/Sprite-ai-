from __future__ import annotations
import json
import re
from typing import Any
from ..client import UltronClient, UltronError
from .actions import Action

SYSTEM = """You are a Windows desktop action planner.
Return ONLY a JSON array of actions. Each action:
{"kind": "open_app|click|type|hotkey|scroll|screenshot|find_window",
 "params": {...}, "description": "..."}
Rules:
- Prefer clicking by window title + control name (UIA), not coordinates.
- If unsure of a coordinate, omit the action.
- Never invent window titles; use names from the user's request.
"""


def plan_from_text(text: str, client: UltronClient) -> list[Action]:
    try:
        raw = client.chat(
            [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": text},
            ],
            temperature=0.1,
            max_tokens=512,
        )
        assert isinstance(raw, str)
        data = _extract_json(raw)
        return [Action(**a) for a in data
                if isinstance(a, dict) and "kind" in a]
    except (UltronError, ValueError, TypeError, KeyError):
        return _fallback_plan(text)


def _extract_json(text: str) -> Any:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("no JSON array found")
    return json.loads(text[start:end + 1])


def _fallback_plan(text: str) -> list[Action]:
    t = text.lower()
    if "打开" in t or "open " in t:
        m = re.search(r"(?:打开|open)\s*([A-Za-z0-9\u4e00-\u9fff ._-]+)",
                      text, re.I)
        if m:
            return [Action("open_app", {"target": m.group(1).strip()}, "open app")]
    if "截图" in t or "screenshot" in t:
        return [Action("screenshot", {}, "take screenshot")]
    if "输入" in t or "type " in t:
        m = re.search(r"(?:输入|type)\s*[:：]?\s*(.+)", text, re.I)
        if m:
            return [Action("type", {"text": m.group(1).strip()}, "type text")]
    return []
