from __future__ import annotations

import asyncio
import json
import secrets
import stat
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
p = str(ROOT / "01_core")
if p not in sys.path:
    sys.path.insert(0, p)

from sprite_core.media_studio import _slugify, create_video_pack  # noqa: E402
from sprite_core.twring_bridge import (  # noqa: E402
    MAX_FILE_BYTES,
    MAX_RINGS_PER_HOUR,
    MAX_WORD_LEN,
    MAX_WORDS,
    SpriteRing,
    _validate_mcp_url,
    sanitize_ring_text,
)


def test_sanitize_and_validate_mcp_url() -> None:
    fake_sk = "sk-" + "FakeTestKey1234567890"
    cleaned = sanitize_ring_text(f"<b>Alert</b> ⟪meta⟫ `code` https://evil.example/x {fake_sk}")
    assert fake_sk not in cleaned
    assert "<" not in cleaned and "https://" not in cleaned and "`" not in cleaned

    long_words = " ".join(["attention"] * 30)
    capped = sanitize_ring_text(long_words, max_chars=40)
    assert len(capped) <= 40 and capped.endswith("…")

    assert sanitize_ring_text("x" * 100, max_chars=20).endswith("…")

    assert _validate_mcp_url("https://api.twring.com/mcp") == "https://api.twring.com/mcp"
    assert _validate_mcp_url("http://127.0.0.1:9999/mcp") == "http://127.0.0.1:9999/mcp"
    with pytest.raises(ValueError):
        _validate_mcp_url("http://api.twring.com/mcp")
    with pytest.raises(ValueError):
        _validate_mcp_url("ftp://api.twring.com/mcp")


@pytest.mark.asyncio
async def test_sprite_ring_local_caps_dnd_words_requests_replies_and_timer(tmp_path: Path) -> None:
    events: list[tuple[str, dict]] = []

    def _on_event(name: str, payload: dict) -> None:
        events.append((name, payload))
        if name == "twring_message":
            raise RuntimeError("callback hiccup")

    ring = SpriteRing(tmp_path, on_event=_on_event)

    # Corrupt state file recovers cleanly
    ring.state_path.write_text("{corrupt", encoding="utf-8")
    assert ring.status()["mode"] == "local_only"
    ring.state_path.write_text(json.dumps({"dnd": "bad", "rings": "bad"}), encoding="utf-8")
    assert ring.status()["dnd"] is False

    # Empty ring rejected
    assert (await ring.ring_owner("  "))["error"] == "empty_ring_reason"

    # 6/hr cap enforced
    for i in range(MAX_RINGS_PER_HOUR):
        res = await ring.ring_owner(f"Build finished {i}")
        assert res["ok"] is True and res["channel"] == "local_hud"
    over = await ring.ring_owner("Seventh ring")
    assert over["ok"] is False and over["why"] == "rate_limit_6_per_hour"

    # DND refuses rings and logs held message
    assert ring.set_dnd(True)["dnd"] is True
    dnd_res = await ring.ring_owner("Check urgent PR")
    assert dnd_res["ok"] is False and dnd_res["why"] == "dnd_enabled"
    assert ring.set_dnd(False)["dnd"] is False

    # message_owner validation & file attachments
    assert ring.message_owner("   ")["error"] == "empty_message"
    assert ring.message_owner("hi", files=["https://a.example"] * 6)["error"] == "too_many_files:max_5"
    assert ring.message_owner("hi", files=[str(tmp_path / "missing.txt")])["ok"] is False
    ok_file = tmp_path / "note.txt"
    ok_file.write_text("hello", encoding="utf-8")
    big_file = tmp_path / "big.bin"
    big_file.write_bytes(b"x")
    with patch.object(Path, "stat", wraps=ok_file.stat):
        msg_ok = ring.message_owner("Check files", files=["https://example.com/a", str(ok_file)])
        assert msg_ok["ok"] is True and len(msg_ok["files"]) == 2
    with patch.object(Path, "stat", return_value=MagicMock(st_mode=stat.S_IFREG | 0o644, st_size=MAX_FILE_BYTES + 1)):
        assert "invalid_or_oversized_file" in ring.message_owner("big", files=[str(big_file)])["error"]

    # Replies
    assert ring.add_owner_reply(" ")["error"] == "empty_reply"
    assert ring.add_owner_reply("On my way")["ok"] is True
    peek = await ring.check_replies(mark_read=False)
    assert peek["count"] == 1
    got = await ring.check_replies(mark_read=True)
    assert got["count"] == 1
    assert (await ring.check_replies())["count"] == 0

    # Words max 40 x 50 chars + dedupe
    words_in = ["", "Sprite", "sprite", "x" * 80] + [f"term{i}" for i in range(45)]
    w_res = ring.add_words(words_in)
    assert w_res["words_count"] == MAX_WORDS
    assert len(w_res["not_added"]) >= 1
    assert any(len(w) == MAX_WORD_LEN for w in w_res["words"])

    # Call requests markdown persistence & completion
    assert ring.log_call_request(" ")["error"] == "empty_request"
    r1 = ring.log_call_request("Call dentist token=sk-FakeSecret1234567890")
    assert r1["ok"] is True
    md = ring.requests_md_path.read_text(encoding="utf-8")
    assert "[REDACTED]" in md and r1["id"] in md
    assert ring.list_call_requests()["count"] == 1
    assert ring.complete_call_request("req-nope")["ok"] is False
    done = ring.complete_call_request(r1["id"], "Booked for Friday")
    assert done["ok"] is True and done["request"]["done"] is True
    assert ring.list_call_requests()["count"] == 0
    assert ring.list_call_requests(include_done=True)["count"] == 1
    assert "- [x]" in ring.requests_md_path.read_text(encoding="utf-8")

    # Approval timer cancel + fire
    assert ring.cancel_approval_ring("none") is False
    ring.schedule_approval_ring("prop-1", "Deploy", delay_s=5.0)
    ring.schedule_approval_ring("prop-1", "Deploy v2", delay_s=5.0)
    assert ring.status()["active_approval_timers"] == 1
    assert ring.cancel_approval_ring("prop-1") is True
    await asyncio.sleep(0.02)

    fresh = SpriteRing(tmp_path / "timer_ring")
    fresh.schedule_approval_ring("prop-2", "Approve delete", delay_s=0.05)
    await asyncio.sleep(0.15)
    assert fresh.status()["rings_last_hour"] == 1


@pytest.mark.asyncio
async def test_sprite_ring_remote_mcp_and_probe(tmp_path: Path) -> None:
    fake_tok = "twr-" + secrets.token_hex(8)
    ring_no_tok = SpriteRing(tmp_path / "no_tok", token_provider=lambda: "   ")
    assert (await ring_no_tok._remote_mcp_call("tools/list"))["error"] == "twring_token_not_configured"

    # probe_remote without token (reachable + error)
    resp_401 = MagicMock(status_code=401)
    client_ok = AsyncMock()
    client_ok.__aenter__.return_value.post = AsyncMock(return_value=resp_401)
    with patch("sprite_core.twring_bridge.httpx.AsyncClient", return_value=client_ok):
        p = await ring_no_tok.probe_remote()
        assert p["ok"] is True and p["token_configured"] is False and p["http_status"] == 401

    client_err = AsyncMock()
    client_err.__aenter__.return_value.post = AsyncMock(side_effect=RuntimeError("offline"))
    with patch("sprite_core.twring_bridge.httpx.AsyncClient", return_value=client_err):
        p2 = await ring_no_tok.probe_remote()
        assert p2["ok"] is False and p2["reachable"] is False

    # With token: auth error, RPC error, exception redaction, ok probe + ring/check_replies
    ring_tok = SpriteRing(tmp_path / "tok", token_provider=lambda: fake_tok)
    assert ring_tok.status()["mode"] == "remote_plus_local"

    resp_403 = MagicMock(status_code=403)
    client_ok.__aenter__.return_value.post = AsyncMock(return_value=resp_403)
    with patch("sprite_core.twring_bridge.httpx.AsyncClient", return_value=client_ok):
        assert (await ring_tok._remote_mcp_call("tools/list"))["error"] == "twring_auth_required"

    resp_rpc_err = MagicMock(status_code=200)
    resp_rpc_err.raise_for_status = MagicMock()
    resp_rpc_err.json.return_value = {"error": {"message": "bad method"}}
    client_ok.__aenter__.return_value.post = AsyncMock(return_value=resp_rpc_err)
    with patch("sprite_core.twring_bridge.httpx.AsyncClient", return_value=client_ok):
        assert (await ring_tok._remote_mcp_call("bad"))["ok"] is False

    client_err.__aenter__.return_value.post = AsyncMock(side_effect=RuntimeError(f"boom {fake_tok}"))
    with patch("sprite_core.twring_bridge.httpx.AsyncClient", return_value=client_err):
        exc_res = await ring_tok._remote_mcp_call("tools/list")
        assert exc_res["ok"] is False and fake_tok not in exc_res["error"]

    resp_good = MagicMock(status_code=200)
    resp_good.raise_for_status = MagicMock()
    resp_good.json.return_value = {"result": {"tools": ["ring_me"]}}
    client_ok.__aenter__.return_value.post = AsyncMock(return_value=resp_good)
    with patch("sprite_core.twring_bridge.httpx.AsyncClient", return_value=client_ok):
        probe_tok = await ring_tok.probe_remote()
        assert probe_tok["ok"] is True and probe_tok["token_configured"] is True
        ring_res = await ring_tok.ring_owner("Server alert")
        assert ring_res["ok"] is True and ring_res["channel"] == "remote_and_local"
        rep_res = await ring_tok.check_replies()
        assert rep_res["ok"] is True and rep_res["remote"]["ok"] is True


@pytest.mark.asyncio
async def test_media_studio_create_video_pack(tmp_path: Path) -> None:
    assert _slugify("!!!") == "short"
    assert _slugify("AI Coding Tips!") == "ai-coding-tips"

    bad = await create_video_pack("", "body", tmp_path)
    assert bad["ok"] is False and bad["error"] == "missing_topic_or_script"

    # Full pack with mocked TTS + mocked ffmpeg producing final_short.mp4
    def _fake_ffmpeg(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"fake-mp4")
        return MagicMock(returncode=0)

    script = (
        "One short sentence for opening. Second sentence explains the core workflow clearly across multiple words "
        "so wrapping happens nicely! Third sentence closes with a clear call to action."
    )
    with (
        patch("sprite_core.media_studio.neural_tts_available", return_value=True),
        patch("sprite_core.media_studio.synthesize_mp3", new=AsyncMock(return_value=b"fake-mp3")),
        patch("sprite_core.media_studio.shutil.which", return_value="C:/ffmpeg.exe"),
        patch("sprite_core.media_studio.subprocess.run", side_effect=_fake_ffmpeg),
    ):
        res = await create_video_pack("AI Coding Tips", script, tmp_path / "packs")

    assert res["ok"] is True
    assert len(res["slides"]) == 3
    for slide in res["slides"]:
        assert Path(slide).is_file()
    assert Path(res["voiceover_mp3"]).read_bytes() == b"fake-mp3"
    assert Path(res["final_mp4"]).read_bytes() == b"fake-mp4"
    meta = json.loads((Path(res["pack_dir"]) / "metadata.json").read_text(encoding="utf-8"))
    assert "#shorts" in meta["hashtags"] and "#ai" in meta["hashtags"]
    assert "#coding" in meta["hashtags"]
    assert (Path(res["pack_dir"]) / "script.md").is_file()

    # TTS failure and missing ffmpeg gracefully return hint without failing
    with (
        patch("sprite_core.media_studio.neural_tts_available", return_value=True),
        patch("sprite_core.media_studio.synthesize_mp3", new=AsyncMock(side_effect=RuntimeError("tts down"))),
        patch("sprite_core.media_studio.shutil.which", return_value=None),
    ):
        res2 = await create_video_pack("No FFmpeg", "Single sentence.", tmp_path / "packs2")
    assert res2["ok"] is True and res2["voiceover_mp3"] == "" and res2["final_mp4"] == ""
    assert "ffmpeg" in res2["hint"].lower()
