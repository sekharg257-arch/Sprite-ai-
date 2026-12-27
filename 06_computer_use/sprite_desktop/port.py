from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

UNTRUSTED_SCREEN_TAG = "untrusted_screen"


@dataclass(frozen=True)
class DesktopObservation:
    """Screen/accessibility observation always tagged as untrusted_screen."""

    window_title: str
    elements: tuple[dict[str, Any], ...] = ()
    text_summary: str = ""
    source_trust: str = UNTRUSTED_SCREEN_TAG


@dataclass(frozen=True)
class DesktopAction:
    """Typed GUI action submitted through HITL policy before dispatch."""

    action_type: str
    target: dict[str, Any] = field(default_factory=dict)
    text: str = ""


class DesktopPort(ABC):
    """Unified 6-tool desktop contract matching DeskDive MCP interface."""

    @abstractmethod
    async def desktop_observe(self) -> DesktopObservation: ...

    @abstractmethod
    async def desktop_act(self, action: DesktopAction) -> dict[str, Any]: ...

    @abstractmethod
    async def overlay_annotate(self, label: str, x: int, y: int) -> dict[str, Any]: ...

    @abstractmethod
    async def session_status(self) -> dict[str, Any]: ...

    @abstractmethod
    async def session_resume(self) -> dict[str, Any]: ...

    @abstractmethod
    async def session_stop(self, reason: str = "user_kill_switch") -> dict[str, Any]: ...
