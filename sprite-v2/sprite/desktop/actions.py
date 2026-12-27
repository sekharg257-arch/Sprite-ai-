from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Action:
    kind: str
    params: dict[str, Any] = field(default_factory=dict)
    description: str = ""


@dataclass
class ActionResult:
    action: Action
    ok: bool
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
