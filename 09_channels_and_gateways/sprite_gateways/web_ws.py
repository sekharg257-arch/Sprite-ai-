from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from sprite_core.policy import redact_secrets
from sprite_gateways.base import BasePlatformAdapter, IncomingMessage, PairingAllowlist


class WebSocketGatewayAdapter(BasePlatformAdapter):
    """Loopback WebSocket HUD gateway adapter enforcing sender allowlist and redaction."""

    channel_name = "web_ws"

    def __init__(
        self,
        allowlist: PairingAllowlist | None = None,
        *,
        publisher: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(allowlist)
        self._publisher = publisher
        self.sent_log: list[dict[str, str]] = []

    async def handle_incoming(self, msg: IncomingMessage) -> dict[str, Any]:
        if not self.authorize(msg):
            return {"ok": False, "error": "sender_not_paired", "channel": self.channel_name}
        return {"ok": True, "channel": self.channel_name, "text": redact_secrets(msg.text)}

    async def send(self, chat_id: str, text: str) -> dict[str, Any]:
        safe_text = redact_secrets(text)
        if self._publisher is not None:
            await self._publisher(chat_id, safe_text)
        self.sent_log.append({"chat_id": chat_id, "text": safe_text})
        return {"ok": True, "channel": self.channel_name, "chat_id": chat_id, "chars": len(safe_text)}
