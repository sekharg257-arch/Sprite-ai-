from __future__ import annotations

import secrets
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.vision_eyes import describe_image_with_gemini, opencv_available, see_and_describe


@pytest.mark.asyncio
async def test_vision_eyes_capture_describe_and_remember(tmp_path: Path) -> None:
    assert opencv_available() is True
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "vis.db")

    fake_cap = {"ok": True, "source": "camera", "width": 640, "height": 480, "path": "", "jpeg": b"\xff\xd8\xffdemo"}
    with (
        patch("sprite_core.vision_eyes.capture_webcam_jpeg", return_value=fake_cap),
        patch(
            "sprite_core.vision_eyes.describe_image_with_gemini",
            new=AsyncMock(return_value={"ok": True, "description": "A red coffee mug on a wooden desk."}),
        ),
    ):
        res = await see_and_describe(
            "camera",
            question="what am I holding",
            api_key="fake-" + secrets.token_hex(8),
            memory=rt.memory,
            remember=True,
        )
    assert res["ok"] is True
    assert res["source_trust"] == "untrusted_screen"
    assert res["remembered"] is True
    assert "coffee mug" in res["description"]
    assert rt.memory.search_facts("coffee mug", user_id="owner")

    # No API key falls back honestly to capture-only message
    fake_cap2 = {"ok": True, "source": "screen", "width": 1280, "height": 720, "path": "", "jpeg": b"\xff\xd8\xffdemo"}
    with patch("sprite_core.vision_eyes.capture_screen_jpeg", return_value=fake_cap2):
        no_key = await see_and_describe("screen", api_key=None)
    assert no_key["vision_model"] == "capture_only"
    assert "GEMINI_API_KEY" in no_key["description"]

    # Brain fast-paths invoke vision_look_camera / vision_look_screen without HITL block
    mock_see = AsyncMock(return_value={"ok": True, "description": "I see a Spider-Man notebook.", "remembered": True})
    with patch("sprite_core.bootstrap_runtime.see_and_describe", new=mock_see):
        cam = await rt.brain.respond("open opencv and remember this")
        assert cam["tool"] == "vision_look_camera"
        assert "Spider-Man notebook" in cam["reply"]
        scr = await rt.brain.respond("what's on my screen")
        assert scr["tool"] == "vision_look_screen"

    # Quick mock test for describe_image_with_gemini HTTP call
    fake_resp = MagicMock()
    fake_resp.raise_for_status = MagicMock()
    fake_resp.json.return_value = {"candidates": [{"content": {"parts": [{"text": "A laptop keyboard."}]}}]}
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value.post = AsyncMock(return_value=fake_resp)

    with patch("sprite_core.vision_eyes.httpx.AsyncClient", return_value=mock_client):
        g = await describe_image_with_gemini(b"jpg", "k-test-123")
    assert g["ok"] is True and "laptop keyboard" in g["description"]
    rt.memory.close()
