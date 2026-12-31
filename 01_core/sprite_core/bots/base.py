"""Declarative BotSpec model for least-privilege specialized Sprite bots."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class BotSpec(BaseModel):
    """Immutable declarative specification sharing the single Sprite core spine."""

    model_config = ConfigDict(frozen=True)

    bot_id: str
    name: str
    description: str
    icon: str
    allowed_tools: tuple[str, ...]
    requires_confirm: bool
    memory_scope: str
    role_instruction: str
    routing_keywords: tuple[str, ...] = ()

    def can_use_tool(self, tool_name: str) -> bool:
        target = tool_name.strip().lower()
        if not target:
            return False
        return target in {tool.lower() for tool in self.allowed_tools}

    def to_public_dict(
        self,
        *,
        last_used_at: str | None = None,
        runs_count: int = 0,
    ) -> dict[str, Any]:
        return {
            "bot_id": self.bot_id,
            "name": self.name,
            "description": self.description,
            "icon": self.icon,
            "allowed_tools": list(self.allowed_tools),
            "requires_confirm": self.requires_confirm,
            "memory_scope": self.memory_scope,
            "last_used_at": last_used_at,
            "runs_count": runs_count,
        }
