from __future__ import annotations

import secrets
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from sprite_gateways.android_bridge import AndroidBridgeAdapter
from sprite_gateways.base import IncomingMessage, PairingAllowlist
from sprite_gateways.cli import app as cli_app
from sprite_gateways.discord import DiscordGatewayAdapter
from sprite_gateways.telegram import TelegramGatewayAdapter
from sprite_gateways.web_ws import WebSocketGatewayAdapter


def test_pairing_allowlist_default_deny() -> None:
    allow = PairingAllowlist()
    assert allow.is_allowed("alice") is False
    allow.allow("alice")
    assert allow.is_allowed("alice") is True
    allow.revoke("alice")
    assert allow.is_allowed("alice") is False


@pytest.mark.asyncio
async def test_websocket_gateway_allowlist_and_redaction() -> None:
    sent: list[tuple[str, str]] = []

    async def _pub(cid: str, text: str) -> None:
        sent.append((cid, text))

    allow = PairingAllowlist({"owner"})
    gw = WebSocketGatewayAdapter(allow, publisher=_pub)
    denied = await gw.handle_incoming(IncomingMessage(channel="web_ws", sender_id="stranger", text="hi"))
    assert denied["ok"] is False

    tok = "sk-" + secrets.token_hex(16)
    ok = await gw.handle_incoming(IncomingMessage(channel="web_ws", sender_id="owner", text=f"k={tok}"))
    assert ok["ok"] is True
    assert tok not in ok["text"]

    out = await gw.send("chat-1", f"secret={tok}")
    assert out["ok"] is True
    assert tok not in sent[0][1]


@pytest.mark.asyncio
async def test_telegram_and_discord_opt_in_adapters() -> None:
    allow = PairingAllowlist({"u1"})
    tg = TelegramGatewayAdapter(allow, bot_token="", enabled=False)
    assert tg.status()["enabled"] is False
    assert (await tg.receive(IncomingMessage("telegram", "u1", "hi")))["ok"] is False
    assert (await tg.send("c1", "hi"))["ok"] is False

    tg_on = TelegramGatewayAdapter(allow, bot_token=secrets.token_urlsafe(8), enabled=True)
    assert (await tg_on.receive(IncomingMessage("telegram", "u2", "hi")))["error"] == "sender_not_paired"
    assert (await tg_on.receive(IncomingMessage("telegram", "u1", "hi")))["ok"] is True
    assert (await tg_on.send("c1", "hello"))["ok"] is True

    dc = DiscordGatewayAdapter(allow, bot_token="", enabled=False)
    assert dc.status()["enabled"] is False
    assert (await dc.receive(IncomingMessage("discord", "u1", "hi")))["ok"] is False
    assert (await dc.send("c1", "hi"))["ok"] is False

    dc_on = DiscordGatewayAdapter(allow, bot_token=secrets.token_urlsafe(8), enabled=True)
    assert (await dc_on.receive(IncomingMessage("discord", "u2", "hi")))["error"] == "sender_not_paired"
    assert (await dc_on.receive(IncomingMessage("discord", "u1", "hi")))["ok"] is True
    assert (await dc_on.send("c1", "hello"))["ok"] is True


@pytest.mark.asyncio
async def test_android_bridge_argv_and_allowlist() -> None:
    allow = PairingAllowlist({"dev-1"})
    adb = AndroidBridgeAdapter(allow)
    with patch("sprite_gateways.android_bridge.shutil.which", return_value=None):
        res = await adb.list_devices()
        assert res["ok"] is False
        assert res["error"] == "adb_not_installed"

    fake = MagicMock(returncode=0, stdout="List of devices attached\ndev-1\tdevice\n")
    with (
        patch("sprite_gateways.android_bridge.shutil.which", return_value="C:/adb.exe"),
        patch.object(AndroidBridgeAdapter, "_run_devices", return_value=fake),
    ):
        res = await adb.list_devices()
        assert res == {"ok": True, "devices": ["dev-1"]}

    assert (await adb.send("dev-2", "hi"))["error"] == "device_not_paired"
    assert (await adb.send("dev-1", "hi"))["requires_hitl"] is True


def test_cli_doctor_and_kill_commands() -> None:
    runner = CliRunner()
    with patch("sprite_gateways.cli.OllamaAdapter.health", return_value={"ok": True, "models": ["qwen3.5:2b"]}):
        res = runner.invoke(cli_app, ["doctor", "--json"])
        assert res.exit_code == 0
        assert '"bind_host": "127.0.0.1"' in res.output
        text_res = runner.invoke(cli_app, ["doctor"])
        assert text_res.exit_code == 0
        assert "SpriteAssistant tier=" in text_res.output

    with patch("sprite_models.ollama_adapter.OllamaAdapter.generate", return_value="pong"):
        ask_res = runner.invoke(cli_app, ["ask", "ping"])
        assert ask_res.exit_code == 0
        assert "pong" in ask_res.output

    kill_res = runner.invoke(cli_app, ["kill"])
    assert kill_res.exit_code == 0
    assert '"killed": true' in kill_res.output
