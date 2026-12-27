from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class IncomingMessage:
    channel: str
    sender_id: str
    text: str
    chat_id: str = ""


class PairingAllowlist:
    """Default-deny DM pairing allowlist adapted from hermes-agent pairing.py."""

    def __init__(self, allowed_senders: set[str] | None = None) -> None:
        self._allowed: set[str] = {s.strip() for s in (allowed_senders or set()) if s.strip()}

    def allow(self, sender_id: str) -> None:
        if sender_id.strip():
            self._allowed.add(sender_id.strip())

    def revoke(self, sender_id: str) -> None:
        self._allowed.discard(sender_id.strip())

    def is_allowed(self, sender_id: str) -> bool:
        return sender_id.strip() in self._allowed


class BasePlatformAdapter(ABC):
    """Unified plugin contract for CLI, WebSocket, Telegram, Discord, Android adapters."""

    channel_name: str = "base"

    def __init__(self, allowlist: PairingAllowlist | None = None) -> None:
        self.allowlist = allowlist or PairingAllowlist()

    def authorize(self, msg: IncomingMessage) -> bool:
        return self.allowlist.is_allowed(msg.sender_id)

    @abstractmethod
    async def send(self, chat_id: str, text: str) -> dict[str, Any]: ...
