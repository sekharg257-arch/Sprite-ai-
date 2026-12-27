from __future__ import annotations

import base64
import secrets
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
for sub in ("01_core", "02_models"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from sprite_core.vault import DpapiVault, _dpapi_protect, _dpapi_unprotect  # noqa: E402
from sprite_core.voice_tts import (  # noqa: E402
    clean_speech_text,
    neural_tts_available,
    resolve_voice,
    resolve_voice_preset,
    synthesize_mp3,
)
from sprite_models.ollama_adapter import OllamaAdapter, _compact_messages  # noqa: E402
from sprite_models.openai_compat_adapter import OpenAICompatAdapter  # noqa: E402


@pytest.mark.asyncio
async def test_ollama_adapter_compaction_unload_models_health() -> None:
    msgs = [
        {"role": "system", "content": "S" * 5000},
        {"role": "user", "content": "U1"},
        {"role": "assistant", "content": "A1"},
        {"role": "user", "content": "U2 " + ("x" * 3000)},
    ]
    comp = _compact_messages(msgs, sys_char_cap=100, max_tail=2)
    assert len(comp) == 3 and len(comp[0]["content"]) == 100 and len(comp[-1]["content"]) == 2000
    assert len(_compact_messages(msgs, sys_char_cap=50, max_tail=0)) == 2

    adapter = OllamaAdapter(model="qwen3.5:2b", host="http://127.0.0.1:11434/", num_ctx=1024)
    sent_payloads: list[dict] = []

    def _resp(status: int, data: dict | None = None, text: str = "") -> MagicMock:
        r = MagicMock(status_code=status, text=text)
        r.raise_for_status = MagicMock()
        if data is None:
            r.json.side_effect = ValueError("not json")
        else:
            r.json.return_value = data
        return r

    seq = [
        _resp(400, {"error": "think unsupported"}),
        _resp(400, None, text="context overflow raw text"),
        _resp(200, {"message": {"content": "Recovered reply"}}),
    ]

    async def _fake_post(url: str, json: dict | None = None):
        sent_payloads.append(json or {})
        return seq.pop(0)

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.post = AsyncMock(side_effect=_fake_post)

    with patch("sprite_models.ollama_adapter.httpx.AsyncClient", return_value=mock_client):
        out = await adapter.generate(msgs)
    assert out == "Recovered reply"
    # First attempt includes think=False and clamps num_ctx >= 2048; third compacts to 4096
    assert sent_payloads[0]["think"] is False and sent_payloads[0]["options"]["num_ctx"] == 2048
    assert "think" not in sent_payloads[1]
    assert sent_payloads[2]["options"]["num_ctx"] == 4096
    assert len(sent_payloads[2]["messages"][0]["content"]) == 2200

    # All 4 attempts return HTTP 400 -> raises RuntimeError
    mock_client.__aenter__.return_value.post = AsyncMock(return_value=_resp(400, {"error": "still bad"}))
    with patch("sprite_models.ollama_adapter.httpx.AsyncClient", return_value=mock_client):
        with pytest.raises(RuntimeError, match="Ollama 400"):
            await adapter.generate(msgs)

    # stream, unload, list_models, health
    mock_client.__aenter__.return_value.post = AsyncMock(return_value=_resp(200, {"message": {"content": "streamed"}}))
    with patch("sprite_models.ollama_adapter.httpx.AsyncClient", return_value=mock_client):
        chunks = [c async for c in adapter.stream([{"role": "user", "content": "hi"}])]
        assert chunks == ["streamed"]
        unloaded = await adapter.unload("qwen3.5:2b")
        assert unloaded == {"unloaded": "qwen3.5:2b", "status_code": 200}

    mock_client.__aenter__.return_value.get = AsyncMock(
        return_value=_resp(200, {"models": [{"name": "qwen3.5:2b"}, {"name": ""}]})
    )
    with patch("sprite_models.ollama_adapter.httpx.AsyncClient", return_value=mock_client):
        assert await adapter.list_models() == ["qwen3.5:2b"]
        h = await adapter.health()
        assert h["ok"] is True and h["models"] == ["qwen3.5:2b"]

    mock_client.__aenter__.return_value.get = AsyncMock(side_effect=ConnectionError("down"))
    with patch("sprite_models.ollama_adapter.httpx.AsyncClient", return_value=mock_client):
        h_err = await adapter.health()
        assert h_err["ok"] is False and "down" in h_err["error"]


@pytest.mark.asyncio
async def test_openai_compat_adapter_key_redaction_and_null_content(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_COMPAT_KEY", raising=False)
    adapter = OpenAICompatAdapter("https://example.invalid/v1/", "demo-model", api_key_env="TEST_COMPAT_KEY")
    assert adapter.has_key() is False
    assert await adapter.list_models() == ["demo-model"]
    assert (await adapter.health())["ok"] is False
    with pytest.raises(RuntimeError, match="Missing API key"):
        await adapter.generate([{"role": "user", "content": "hi"}])

    fake_key = "nv-" + secrets.token_hex(10)
    fake_secret = "sk-" + "FakeSecretPayload12345"
    adapter_with_key = OpenAICompatAdapter(
        "https://example.invalid/v1",
        "nvidia/nemotron",
        api_key_env="TEST_COMPAT_KEY",
        key_provider=lambda: f"  {fake_key}  ",
    )
    assert adapter_with_key.has_key() is True
    assert (await adapter_with_key.health())["ok"] is True

    captured: dict = {}

    async def _post(url: str, json: dict, headers: dict):
        captured["json"] = json
        captured["headers"] = headers
        r = MagicMock()
        r.raise_for_status = MagicMock()
        r.json.return_value = {"choices": [{"message": {"content": "Hello!"}}]}
        return r

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.post = AsyncMock(side_effect=_post)
    with patch("sprite_models.openai_compat_adapter.httpx.AsyncClient", return_value=mock_client):
        reply = await adapter_with_key.generate([{"role": "user", "content": f"use {fake_secret}"}])
    assert reply == "Hello!"
    assert fake_secret not in captured["json"]["messages"][0]["content"]
    assert "[REDACTED]" in captured["json"]["messages"][0]["content"]

    # Empty choices returns ""
    empty_resp = MagicMock()
    empty_resp.raise_for_status = MagicMock()
    empty_resp.json.return_value = {"choices": []}
    mock_client.__aenter__.return_value.post = AsyncMock(return_value=empty_resp)
    with patch("sprite_models.openai_compat_adapter.httpx.AsyncClient", return_value=mock_client):
        assert await adapter_with_key.generate([{"role": "user", "content": "hi"}]) == ""

    # JSON "content": null (reasoning models) must return "" instead of literal "None"
    null_resp = MagicMock()
    null_resp.raise_for_status = MagicMock()
    null_resp.json.return_value = {"choices": [{"message": {"content": None}}]}
    mock_client.__aenter__.return_value.post = AsyncMock(return_value=null_resp)
    with patch("sprite_models.openai_compat_adapter.httpx.AsyncClient", return_value=mock_client):
        chunks = [c async for c in adapter_with_key.stream([{"role": "user", "content": "hi"}])]
        assert chunks == [""]


def test_dpapi_vault_dev_only_allowlist_and_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Exercise DEV_ONLY fallback on non-Windows mode
    with patch("sprite_core.vault.os.name", "posix"):
        protected = _dpapi_protect(b"supersecret")
        assert protected.startswith(b"DEV_ONLY:")
        assert _dpapi_unprotect(protected) == b"supersecret"
        with pytest.raises(RuntimeError, match="non-Windows"):
            _dpapi_unprotect(b"RAW_DPAPI_BLOB")

    vault = DpapiVault(tmp_path / "vault")
    with pytest.raises(ValueError, match="Unsupported API key"):
        vault.set_secret("ARBITRARY_KEY", "1234567890")
    with pytest.raises(ValueError, match="too short"):
        vault.set_secret("GEMINI_API_KEY", "short")

    fake_val = "fake-" + secrets.token_hex(8)
    fake_twr = "twr-" + secrets.token_hex(8)
    fake_env = "env-" + secrets.token_hex(8)
    monkeypatch.setenv("OPENAI_API_KEY", fake_env)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    with patch("sprite_core.vault.os.name", "posix"):
        saved = vault.set_secret("gemini_api_key", fake_val)
        assert saved == {"key_name": "GEMINI_API_KEY", "configured": True, "last4": fake_val[-4:]}
        assert vault.get_secret("GEMINI_API_KEY") == fake_val
        assert vault.set_secret("TWRING_TOKEN", fake_twr)["configured"] is True
        assert vault.get_secret("TWRING_TOKEN") == fake_twr
        assert vault.get_secret("OPENAI_API_KEY") == fake_env
        assert vault.get_secret("NVIDIA_API_KEY") is None

        # Corrupt vault blob falls back to env and reports source=none when env absent
        bad_blob = vault._blob_path("NVIDIA_API_KEY")
        bad_blob.parent.mkdir(parents=True, exist_ok=True)
        bad_blob.write_bytes(b"DEV_ONLY:" + base64.b64encode(b"\xff\xfe"))
        summary = {item["key_name"]: item for item in vault.status_summary()}
        assert summary["GEMINI_API_KEY"]["source"] == "dpapi_vault"
        assert summary["GEMINI_API_KEY"]["hint"] == f"...{fake_val[-4:]}"
        assert summary["OPENAI_API_KEY"]["source"] == "env"
        assert summary["OPENROUTER_API_KEY"]["source"] == "none"
        assert summary["NVIDIA_API_KEY"]["source"] == "none"

        assert vault.delete_secret("GEMINI_API_KEY") is True
        assert vault.delete_secret("GEMINI_API_KEY") is False
        assert vault.get_secret("GEMINI_API_KEY") is None


@pytest.mark.asyncio
async def test_voice_tts_presets_clean_resolve_and_synth() -> None:
    assert resolve_voice_preset("ryan_charon")[0] == "ryan_charon"  # type: ignore[index]
    assert resolve_voice_preset("jarvis")[0] == "ryan_charon"  # type: ignore[index]
    assert resolve_voice_preset("please switch to female voice")[0] == "neerja_aoede"  # type: ignore[index]
    assert resolve_voice_preset("zzz-unknown") is None

    assert resolve_voice("en-IN", "hi-IN") == "hi-IN-SwaraNeural"
    assert resolve_voice("en-IN", "en-US-CustomNeural") == "en-US-CustomNeural"
    assert resolve_voice("te-IN") == "te-IN-ShrutiNeural"
    assert resolve_voice("xx-XX") == "en-IN-NeerjaExpressiveNeural"

    cleaned = clean_speech_text("Hello **world** 🚀 visit https://example.com/a   now", max_chars=40)
    assert "**" not in cleaned and "🚀" not in cleaned and "link" in cleaned

    with patch("sprite_core.voice_tts.neural_tts_available", return_value=False):
        with pytest.raises(RuntimeError, match="edge_tts_not_installed"):
            await synthesize_mp3("Hello")

    assert isinstance(neural_tts_available(), bool)

    class _FakeComm:
        def __init__(self, text: str, voice: str) -> None:
            self.text = text
            self.voice = voice

        async def stream(self):
            yield {"type": "WordBoundary", "data": "ignored"}
            yield {"type": "audio", "data": b"abc"}
            yield {"type": "audio", "data": bytearray(b"def")}

    fake_edge = types.SimpleNamespace(Communicate=_FakeComm)
    with (
        patch("sprite_core.voice_tts.neural_tts_available", return_value=True),
        patch.dict(sys.modules, {"edge_tts": fake_edge}),
    ):
        assert await synthesize_mp3("   ") == b""
        assert await synthesize_mp3("Hello Sprite", lang="en-GB-jarvis") == b"abcdef"
