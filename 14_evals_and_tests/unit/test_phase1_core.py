from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from sprite_core.config import load_settings
from sprite_core.events import EventBus
from sprite_core.mcp_bus import MCPBus, MCPToolSpec
from sprite_core.models import (
    ActivityTag,
    ApprovalToken,
    OrbState,
    RiskTier,
    ToolProposal,
)
from sprite_core.policy import effective_risk_tier, redact_mapping, redact_secrets, verify_approval
from sprite_core.registry import SpriteRegistries
from sprite_core.router import SpriteRouter
from sprite_core.server import create_app
from sprite_gateways.base import BasePlatformAdapter, IncomingMessage, PairingAllowlist
from sprite_gateways.cli import app as cli_app
from sprite_models.ollama_adapter import OllamaAdapter
from sprite_models.openai_compat_adapter import OpenAICompatAdapter


class FakeModel:
    async def generate(self, messages: list[dict[str, str]], **kwargs: object) -> str:
        return f"echo:{messages[-1]['content']}"


def test_config_forces_loopback_and_disables_hotload(tmp_path: Path) -> None:
    cfg = load_settings()
    assert cfg.bind_host == "127.0.0.1"
    assert cfg.policy.allow_hot_load_unsigned_code is False
    bad = tmp_path / "bad.toml"
    bad.write_text('[sprite]\nbind_host = "0.0.0.0"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="127.0.0.1"):
        load_settings(bad)


def test_policy_redaction_and_risk_escalation() -> None:
    tok_sk = "sk-" + "a" * 24
    tok_nv = "nvapi-" + "b" * 24
    tok_gh = "ghp_" + "c" * 24
    assert redact_secrets(tok_sk) == "[REDACTED]"
    assert redact_secrets(tok_nv) == "[REDACTED]"
    assert redact_secrets(tok_gh) == "[REDACTED]"
    assert redact_mapping({"k": [f"Bearer {'d' * 24}"]}) == {"k": ["[REDACTED]"]}

    p_doc = ToolProposal(
        proposal_id="p1",
        tool_name="note_update",
        server_id="local",
        args={"x": 1},
        risk_tier=RiskTier.SCOPED_WRITE,
        summary="update note",
        source_trust="untrusted_doc",
    )
    assert effective_risk_tier(p_doc) == RiskTier.MUTATION

    p_del = ToolProposal(
        proposal_id="p2",
        tool_name="delete_file",
        server_id="fs",
        args={"path": "tmp.txt"},
        risk_tier=RiskTier.READ_ONLY,
        summary="delete file",
    )
    assert effective_risk_tier(p_del) == RiskTier.DESTRUCTIVE


def test_verify_approval_gates() -> None:
    p = ToolProposal(
        proposal_id="p10",
        tool_name="delete_temp",
        server_id="fs",
        args={"path": "a.txt"},
        risk_tier=RiskTier.DESTRUCTIVE,
        summary="delete file",
    )
    ok, reason = verify_approval(p, None)
    assert not ok and reason == "hitl_required_tier_3"

    good_tok = ApprovalToken(
        proposal_id="p10",
        args_sha256=p.args_sha256(),
        approver_channel="voice",
        voiceprint_verified=False,
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    assert verify_approval(p, good_tok) == (False, "voiceprint_required_for_tier3")

    ui_tok = ApprovalToken(
        proposal_id="p10",
        args_sha256=p.args_sha256(),
        approver_channel="ui",
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    assert verify_approval(p, ui_tok) == (True, "approved")

    bad_hash = ui_tok.model_copy(update={"args_sha256": "deadbeef"})
    assert verify_approval(p, bad_hash) == (False, "args_hash_mismatch")

    bad_id = ui_tok.model_copy(update={"proposal_id": "other"})
    assert verify_approval(p, bad_id) == (False, "proposal_id_mismatch")

    expired = ui_tok.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=5)})
    assert verify_approval(p, expired) == (False, "approval_expired")

    read_p = ToolProposal(
        proposal_id="r1",
        tool_name="search",
        server_id="web",
        args={"q": "x"},
        risk_tier=RiskTier.READ_ONLY,
        summary="read",
    )
    assert verify_approval(read_p, None) == (True, "auto_allowed")


def test_registry_isolation() -> None:
    regs = SpriteRegistries()
    regs.models.register("ollama", object())
    assert regs.models.contains("OLLAMA")
    assert regs.models.names() == ["ollama"]
    assert not regs.memory.contains("ollama")
    with pytest.raises(ValueError):
        regs.models.register(" ", object())
    with pytest.raises(KeyError):
        regs.models.get("missing")


async def test_event_bus_and_router_and_mcp_bus() -> None:
    bus = EventBus(max_queue_size=2)
    q = bus.subscribe()
    await bus.publish("t1", OrbState.LISTENING, {"s": "sk-" + "z" * 24}, activity=ActivityTag.SONIC)
    await bus.publish("t2", OrbState.THINKING)
    await bus.publish("t3", OrbState.IDLE)
    assert q.qsize() == 2
    assert len(bus.recent(5)) == 3
    bus.unsubscribe(q)

    mcp = MCPBus()
    mcp.register_server("local", {"transport": "stdio"})

    async def echo_handler(args: dict[str, object]) -> str:
        return f"ran:{args}"

    mcp.register_tool(
        MCPToolSpec("local", "run_shell", "shell exec", {}, RiskTier.READ_ONLY, handler=echo_handler)
    )
    assert len(mcp.list_tools()) == 1
    prop = mcp.build_proposal("prop1", "local", "run_shell", {"cmd": "ls"})
    assert prop.risk_tier == RiskTier.MUTATION

    cfg = load_settings()
    router = SpriteRouter(cfg, event_bus=bus, mcp_bus=mcp)
    chat_res = await router.chat("hello", model_adapter=FakeModel(), system_prompt="sys")
    assert chat_res["ok"] and chat_res["reply"] == "echo:hello"

    blocked = await router.execute_proposal(prop, None)
    assert not blocked["ok"] and blocked["status"] == "blocked"
    assert len(router.pending_proposals()) == 1

    tok = ApprovalToken(
        proposal_id="prop1",
        args_sha256=prop.args_sha256(),
        approver_channel="ui",
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    ran = await router.execute_proposal(prop, tok)
    assert ran["ok"] and ran["status"] == "executed"

    killed_called = False

    async def on_kill() -> None:
        nonlocal killed_called
        killed_called = True

    router.add_kill_callback(on_kill)
    kres = await router.kill("esc_double")
    assert kres["killed"] and killed_called
    assert (await router.chat("after", model_adapter=FakeModel()))["error"] == "cancelled_by_kill_switch"
    router.reset_kill()
    assert (await router.chat("ok", model_adapter=FakeModel()))["ok"]


def test_fastapi_server_auth_and_routes() -> None:
    cfg = load_settings()
    router = SpriteRouter(cfg)
    router.registries.models.register("ollama", FakeModel())
    tok_val = secrets.token_urlsafe(12)
    app = create_app(cfg, router=router, session_token=tok_val)
    client = TestClient(app)

    assert client.get("/api/v1/health").json()["ok"] is True
    assert client.post("/api/v1/chat", json={"prompt": "hi"}).status_code == 401
    hdr = {"Authorization": f"Bearer {tok_val}"}
    assert client.post("/api/v1/chat", json={"prompt": "hi"}, headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert client.post("/api/v1/chat", json={"prompt": "hi"}, headers=hdr).json()["reply"] == "echo:hi"
    assert client.post("/api/v1/chat", json={"prompt": "hi", "adapter": "nope"}, headers=hdr).status_code == 404
    assert client.get("/api/v1/proposals", headers=hdr).json() == {"proposals": []}
    assert client.post("/api/v1/kill", json={"reason": "test"}, headers=hdr).json()["killed"] is True


async def test_model_adapters_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    oa = OllamaAdapter(model="qwen3.5:2b")
    assert oa.estimate_tokens("abcd" * 5) == 5

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"message": {"content": "hi local"}, "models": [{"name": "qwen3.5:2b"}]}
    mock_client = AsyncMock()
    mock_client.post.return_value = mock_resp
    mock_client.get.return_value = mock_resp
    mock_client.__aenter__.return_value = mock_client

    with patch("sprite_models.ollama_adapter.httpx.AsyncClient", return_value=mock_client):
        assert await oa.generate([{"role": "user", "content": "hi"}]) == "hi local"
        chunks = [c async for c in oa.stream([{"role": "user", "content": "hi"}])]
        assert chunks == ["hi local"]
        assert (await oa.unload())["unloaded"] == "qwen3.5:2b"
        assert (await oa.health())["ok"] is True

    oc = OpenAICompatAdapter("https://example.invalid/v1", "demo-model", api_key_env="TEST_SPRITE_KEY")
    monkeypatch.delenv("TEST_SPRITE_KEY", raising=False)
    assert (await oc.health())["ok"] is False
    with pytest.raises(RuntimeError, match="TEST_SPRITE_KEY"):
        await oc.generate([{"role": "user", "content": "hi"}])

    monkeypatch.setenv("TEST_SPRITE_KEY", "unit-test-placeholder")
    c_resp = MagicMock()
    c_resp.raise_for_status = MagicMock()
    c_resp.json.return_value = {"choices": [{"message": {"content": "hi cloud"}}]}
    c_client = AsyncMock()
    c_client.post.return_value = c_resp
    c_client.__aenter__.return_value = c_client
    with patch("sprite_models.openai_compat_adapter.httpx.AsyncClient", return_value=c_client):
        assert await oc.generate([{"role": "user", "content": "hi"}]) == "hi cloud"
        assert await oc.list_models() == ["demo-model"]


def test_pairing_allowlist_and_cli() -> None:
    al = PairingAllowlist()
    assert not al.is_allowed("u1")
    al.allow("u1")
    assert al.is_allowed("u1")
    al.revoke("u1")
    assert not al.is_allowed("u1")

    class DummyAdapter(BasePlatformAdapter):
        async def send(self, chat_id: str, text: str) -> dict[str, str]:
            return {"chat_id": chat_id, "text": text}

    da = DummyAdapter(PairingAllowlist({"owner"}))
    assert da.authorize(IncomingMessage("cli", "owner", "hi"))
    assert not da.authorize(IncomingMessage("cli", "stranger", "hi"))

    runner = CliRunner()
    res_kill = runner.invoke(cli_app, ["kill"])
    assert res_kill.exit_code == 0 and '"killed": true' in res_kill.output
    with patch("sprite_gateways.cli.OllamaAdapter.health", new=AsyncMock(return_value={"ok": True, "models": ["qwen3.5:2b"]})):
        res_doc = runner.invoke(cli_app, ["doctor", "--json"])
        assert res_doc.exit_code == 0 and "tier_1_hybrid" in res_doc.output
