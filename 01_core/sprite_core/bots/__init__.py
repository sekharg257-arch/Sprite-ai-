"""Specialized declarative bot specs and least-privilege registry for SpriteAssistant."""

from sprite_core.bots.base import BotSpec
from sprite_core.bots.registry import BotRegistry
from sprite_core.bots.specs import BOT_SPECS_BY_ID, CORE_BOT_SPECS

__all__ = [
    "BOT_SPECS_BY_ID",
    "CORE_BOT_SPECS",
    "BotRegistry",
    "BotSpec",
]
