from __future__ import annotations

import secrets
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.realtime_voice import (
    _extract_gemini_events,
    _extract_openai_events,
    build_gemini_setup,
    build_gemini_ws_url,
    build_openai_session_update,
)
from sprite_core.server import create_app
from sprite_core.vault import DpapiVault


def test_realtime_protocol_builders_and_extractors() -> None:
    fake = "test-key-" + secrets.token_hex(6)
    assert fake in build_gemini_ws_url(fake)
    setup = build_gemini_setup(voice="Puck")
    assert setup["setup"]["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert setup["setup"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Puck"

    oa = build_openai_session_update(voice="alloy")
    assert oa["type"] == "session.update"
    assert oa["session"]["input_audio_format"] == "pcm16"
    assert oa["session"]["turn_detection"]["type"] == "server_vad"

    gem_evs = _extract_gemini_events(
        {
            "serverContent": {
                "interrupted": True,
                "inputTranscription": {"text": "hi"},
                "outputTranscription": {"text": "hey there"},
                "modelTurn": {"parts": [{"inlineData": {"data": "AAAA"}}]},
            }
        }
    )
    types = [e["type"] for e in gem_evs]
    assert "interrupted" in types and "transcript" in types and "audio" in types
    assert _extract_gemini_events({}) == []

    assert _extract_openai_events({"type": "response.audio.delta", "delta": "BBBB"})[0]["type"] == "audio"
    assert _extract_openai_events({"type": "input_audio_buffer.speech_started"})[0]["type"] == "interrupted"
    assert _extract_openai_events({"type": "response.audio_transcript.delta", "delta": "yo"})[0]["role"] == "sprite"
    assert _extract_openai_events({"type": "conversation.item.input_audio_transcription.completed", "transcript": "sup"})[0]["role"] == "user"
    assert _extract_openai_events({"type": "error", "error": {"message": "bad key"}})[0]["type"] == "error"


def test_ws_realtime_rejects_missing_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "rt.db")
    rt.vault = DpapiVault(tmp_path / "vault")
    app = create_app(rt.settings, runtime=rt, session_token=secrets.token_urlsafe(12))
    client = TestClient(app)

    health = client.get("/api/v1/health").json()
    assert health["realtime_providers"] == {"gemini": False, "openai": False}

    with client.websocket_connect("/ws/realtime?provider=gemini") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error"
        assert "GEMINI_API_KEY" in msg["message"]
    rt.memory.close()
