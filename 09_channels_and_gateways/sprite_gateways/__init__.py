"""Multi-channel gateway adapters & CLI (NousResearch/hermes-agent pattern)."""

from sprite_gateways.android_bridge import AndroidBridgeAdapter
from sprite_gateways.base import BasePlatformAdapter, IncomingMessage, PairingAllowlist
from sprite_gateways.discord import DiscordGatewayAdapter
from sprite_gateways.telegram import TelegramGatewayAdapter
from sprite_gateways.web_ws import WebSocketGatewayAdapter

__all__ = [
    "AndroidBridgeAdapter",
    "BasePlatformAdapter",
    "DiscordGatewayAdapter",
    "IncomingMessage",
    "PairingAllowlist",
    "TelegramGatewayAdapter",
    "WebSocketGatewayAdapter",
]
