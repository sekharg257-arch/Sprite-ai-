from __future__ import annotations

from typing import Any

from sprite_core.policy import redact_secrets
from sprite_gateways.base import BasePlatformAdapter, IncomingMessage, PairingAllowlist


class TelegramGatewayAdapter(BasePlatformAdapter):
    """Opt-in Telegram adapter gated by default-deny PairingAllowlist."""

    channel_name = "telegram"

    def __init__(
        self,
        allowlist: PairingAllowlist | None = None,
        *,
        bot_token: str = "",
        enabled: bool = False,
    ) -> None:
        super().__init__(allowlist)
        self._bot_token = bot_token
        self.enabled = enabled

    def status(self) -> dict[str, Any]:
        return {
            "channel": self.channel_name,
            "enabled": self.enabled,
            "token_configured": bool(self._bot_token),
        }

    async def receive(self, msg: IncomingMessage) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "error": "telegram_disabled"}
        if not self.authorize(msg):
            return {"ok": False, "error": "sender_not_paired"}
        return {"ok": True, "channel": self.channel_name, "text": redact_secrets(msg.text)}

    async def send(self, chat_id: str, text: str) -> dict[str, Any]:
        if not self.enabled or not self._bot_token:
            return {"ok": False, "error": "telegram_not_configured"}
        return {
            "ok": True,
            "channel": self.channel_name,
            "chat_id": chat_id,
            "queued_chars": len(redact_secrets(text)),
        }
