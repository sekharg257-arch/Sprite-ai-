from __future__ import annotations
import re
from .actions import Action

BLOCKED_KINDS = {"shutdown", "format_disk", "registry_edit", "delete_recycle"}
BLOCKED_TEXT_PATTERNS = (
    r"shutdown\s+/[sr]", r"format\s+[a-z]:", r"reg\s+delete",
    r"del\s+/[sqf]", r"rmdir\s+/s", r"remove-item\s+-recurse",
)


def is_blocked(action: Action) -> tuple[bool, str]:
    if action.kind in BLOCKED_KINDS:
        return True, f"blocked action kind: {action.kind}"
    blob = f"{action.kind} {action.params}"
    for pat in BLOCKED_TEXT_PATTERNS:
        if re.search(pat, blob, re.I):
            return True, f"blocked pattern: {pat}"
    return False, ""


def needs_confirmation(action: Action) -> bool:
    return action.kind in {"click", "hotkey", "open_app", "type"}
