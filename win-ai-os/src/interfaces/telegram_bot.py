"""Owner-locked Telegram control adapter using strict numeric user ID verification."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from common.schemas import SideEffectClass, TaintLevel
from common.telemetry import AuditStore
from common.vault import SecretBroker, SecretVaultError


class TelegramUpdate(BaseModel):
    """Inbound Telegram update envelope with strict non-coercing integer sender ID."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    update_id: StrictInt = Field(ge=0)
    from_user_id: StrictInt
    chat_id: StrictInt
    username: str = ""
    text: str = ""
    voice_transcript: str | None = None
    voice_file_id: str | None = None
    is_edited: bool = False
    is_forwarded: bool = False
    forward_from_user_id: StrictInt | None = None
    forward_origin: str | None = None


class TelegramBotResponse(BaseModel):
    """Fail-closed response returned after processing a TelegramUpdate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    accepted: bool
    command: str
    reply_text: str
    reason: str
    chat_id: int
    killed: bool = False


class TelegramTransport(Protocol):
    """Transport adapter delivering replies and optional voice-note transcripts."""

    def send_message(self, chat_id: int, text: str, *, bot_token: str) -> bool:
        """Send reply text to chat_id using an ephemeral broker-fetched bot_token."""

    def fetch_voice_transcript(self, voice_file_id: str, *, bot_token: str) -> str | None:
        """Transcribe a Telegram voice note by file identifier."""


class MockTelegramTransport:
    """Deterministic in-memory transport recording replies without storing bot tokens."""

    def __init__(self, voice_transcripts: dict[str, str] | None = None) -> None:
        self._voice_transcripts: dict[str, str] = dict(voice_transcripts or {})
        self.sent_messages: list[tuple[int, str]] = []
        self.token_seen_count = 0

    def send_message(self, chat_id: int, text: str, *, bot_token: str) -> bool:
        """Record (chat_id, text) without retaining or logging bot_token."""
        if not bot_token:
            return False
        self.token_seen_count += 1
        self.sent_messages.append((chat_id, text))
        return True

    def fetch_voice_transcript(self, voice_file_id: str, *, bot_token: str) -> str | None:
        """Return deterministic mock transcript for voice_file_id."""
        if not bot_token:
            return None
        self.token_seen_count += 1
        return self._voice_transcripts.get(voice_file_id)

    def __repr__(self) -> str:
        return f"<MockTelegramTransport sent={len(self.sent_messages)}>"


class OwnerLockedTelegramBot:
    """Telegram adapter locked strictly to one positive numeric owner user ID."""

    def __init__(
        self,
        owner_user_id: int,
        secret_broker: SecretBroker,
        audit_store: AuditStore | None = None,
        transport: TelegramTransport | None = None,
        *,
        token_secret_name: str = "TELEGRAM_BOT_TOKEN",  # noqa: S107 - vault key name, not a secret
        status_callback: Callable[[], str] | None = None,
        kill_callback: Callable[[str], int] | None = None,
        prompt_callback: Callable[[str], str] | None = None,
        kill_epoch_provider: Callable[[], int] | None = None,
    ) -> None:
        if isinstance(owner_user_id, bool) or not isinstance(owner_user_id, int):
            raise ValueError("owner_user_id must be a strict positive int")
        if owner_user_id <= 0:
            raise ValueError("owner_user_id must be > 0")
        self._owner_user_id = owner_user_id
        self._secret_broker = secret_broker
        self._audit = audit_store
        self._transport: TelegramTransport = (
            transport if transport is not None else MockTelegramTransport()
        )
        self._token_secret_name = token_secret_name
        self._status_cb = status_callback or (lambda: "WinAI-OS status: ok")
        self._kill_cb = kill_callback
        self._prompt_cb = prompt_callback
        self._kill_epoch_provider = kill_epoch_provider or (lambda: 0)

    @property
    def owner_user_id(self) -> int:
        """Immutable positive numeric Telegram ID authorized to control the daemon."""
        return self._owner_user_id

    def _fetch_bot_token(self) -> str:
        env = self._secret_broker.build_subprocess_env((self._token_secret_name,))
        token = env.get(self._token_secret_name, "")
        if not token:
            raise SecretVaultError("missing Telegram bot token in secret broker")
        return token

    def _authorize(self, update: TelegramUpdate) -> tuple[bool, str]:
        if isinstance(update.from_user_id, bool) or not isinstance(update.from_user_id, int):
            return False, "invalid_sender_id_type"
        if update.from_user_id <= 0:
            return False, "non_positive_sender_id"
        if update.chat_id <= 0:
            return False, "non_private_chat_rejected"
        if update.is_edited:
            return False, "edited_update_rejected"
        if (
            update.is_forwarded
            or update.forward_from_user_id is not None
            or update.forward_origin is not None
        ):
            return False, "forwarded_spoof_rejected"
        if update.from_user_id != self._owner_user_id:
            return False, "owner_id_mismatch"
        return True, "authorized"

    def _log_audit(
        self,
        *,
        action: str,
        decision: str,
        taint: TaintLevel,
        side_effect: SideEffectClass,
        details: dict[str, object],
    ) -> None:
        if self._audit is None:
            return
        scrubbed_details = self._secret_broker.scrub_obj(details)
        self._audit.append(
            actor="interface.telegram",
            action=self._secret_broker.scrub(action),
            decision=self._secret_broker.scrub(decision),
            kill_epoch=self._kill_epoch_provider(),
            taint_level=taint,
            side_effect_class=side_effect,
            details=scrubbed_details,
        )

    def _send_reply(self, chat_id: int, text: str) -> str:
        clean_reply = self._secret_broker.scrub(text)
        try:
            token = self._fetch_bot_token()
        except SecretVaultError:
            return clean_reply
        self._transport.send_message(chat_id, clean_reply, bot_token=token)
        return clean_reply

    def _resolve_input_text(self, update: TelegramUpdate) -> str:
        text = update.text.strip()
        if text:
            return self._secret_broker.scrub(text)
        if update.voice_transcript:
            return self._secret_broker.scrub(update.voice_transcript.strip())
        if update.voice_file_id:
            try:
                token = self._fetch_bot_token()
            except SecretVaultError:
                return ""
            transcript = self._transport.fetch_voice_transcript(
                update.voice_file_id, bot_token=token
            )
            return self._secret_broker.scrub(transcript.strip()) if transcript else ""
        return ""

    def _dispatch_command(self, raw_input: str) -> tuple[str, str, bool]:
        if raw_input.startswith("/help"):
            return (
                "/help",
                "Commands: /status, /kill [reason], /help, or send text/voice prompt.",
                False,
            )
        if raw_input.startswith("/status"):
            return "/status", self._secret_broker.scrub(self._status_cb()), False
        if raw_input.startswith("/kill"):
            reason = raw_input[len("/kill") :].strip() or "telegram_owner_kill"
            if self._kill_cb is not None:
                epoch = self._kill_cb(reason)
                return "/kill", f"Kill switch tripped (epoch={epoch}).", True
            return "/kill", "Kill switch callback requested (unwired).", True
        if self._prompt_cb is not None:
            result = self._prompt_cb(raw_input)
            return "prompt", self._secret_broker.scrub(result), False
        return "prompt", f"Queued owner prompt ({len(raw_input)} chars).", False

    def _reject_response(
        self,
        update: TelegramUpdate,
        *,
        command: str,
        reason: str,
        taint: TaintLevel,
        details: dict[str, object],
    ) -> TelegramBotResponse:
        self._log_audit(
            action="telegram.update",
            decision="deny",
            taint=taint,
            side_effect=SideEffectClass.READ,
            details=details,
        )
        return TelegramBotResponse(
            accepted=False,
            command=command,
            reply_text="",
            reason=reason,
            chat_id=update.chat_id,
            killed=False,
        )

    def handle_update(self, update: TelegramUpdate) -> TelegramBotResponse:
        """Validate strict owner numeric ID and dispatch authorized text/voice commands."""
        ok, reason = self._authorize(update)
        if not ok:
            return self._reject_response(
                update,
                command="blocked",
                reason=reason,
                taint=TaintLevel.UNTRUSTED_COMMS,
                details={
                    "update_id": update.update_id,
                    "from_user_id": update.from_user_id,
                    "reason": reason,
                    "username_ignored": bool(update.username),
                },
            )
        clean_input = self._resolve_input_text(update)
        if not clean_input:
            return self._reject_response(
                update,
                command="empty",
                reason="empty_payload",
                taint=TaintLevel.TRUSTED_OWNER,
                details={"update_id": update.update_id, "reason": "empty_payload"},
            )
        command, reply_body, killed = self._dispatch_command(clean_input)
        clean_reply = self._send_reply(update.chat_id, reply_body)
        side_effect = SideEffectClass.PRIVILEGED if command == "/kill" else SideEffectClass.READ
        self._log_audit(
            action=f"telegram.cmd:{command}",
            decision="allow",
            taint=TaintLevel.TRUSTED_OWNER,
            side_effect=side_effect,
            details={"update_id": update.update_id, "command": command, "killed": killed},
        )
        return TelegramBotResponse(
            accepted=True,
            command=command,
            reply_text=clean_reply,
            reason="ok",
            chat_id=update.chat_id,
            killed=killed,
        )

    def __repr__(self) -> str:
        configured = self._secret_broker.has(self._token_secret_name)
        return (
            f"<OwnerLockedTelegramBot owner_user_id={self._owner_user_id} "
            f"token_configured={configured}>"
        )
