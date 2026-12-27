from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.models import ApprovalToken
from sprite_core.server import create_app
from sprite_core.system_tools import (
    build_email_compose_url,
    build_google_search_url,
    build_whatsapp_compose_url,
    build_youtube_url,
    get_system_telemetry,
    list_dir_safe,
    open_app,
    run_approved_terminal,
    run_readonly_terminal,
    validate_open_url,
    write_approved_file,
    write_note,
)


class _StubModel:
    def __init__(self) -> None:
        self.last_messages: list[dict[str, str]] = []
        self.last_kwargs: dict[str, object] = {}

    async def generate(self, messages: list[dict[str, str]], **kwargs: object) -> str:
        self.last_messages = messages
        self.last_kwargs = kwargs
        return "Hello from Sprite! [SAVE_MEMORY: user.favorite = web_slinging]"


def test_system_tools_urls_and_safe_io(tmp_path: Path) -> None:
    assert "youtube.com/results?search_query=lofi+beats" in build_youtube_url("lofi beats")
    assert build_youtube_url("") == "https://www.youtube.com"
    assert "google.com/search?q=weather" in build_google_search_url("weather")
    assert "wa.me/919876543210" in build_whatsapp_compose_url("+91 98765 43210", "hello")
    assert build_whatsapp_compose_url("Amma", "hi").startswith("whatsapp://send?text=")
    assert "mail.google.com" in build_email_compose_url("a@b.com", "Hi", "Body", provider="gmail")
    assert "outlook.live.com" in build_email_compose_url("a@b.com", "Hi", "Body", provider="outlook")
    assert validate_open_url("https://example.com") == "https://example.com"
    with pytest.raises(ValueError, match="Disallowed URL scheme"):
        validate_open_url("javascript:alert(1)")

    note = write_note(tmp_path / "notes", "Test Note", f"secret=sk-{secrets.token_hex(12)}")
    assert note["ok"] is True
    assert "[REDACTED]" in Path(note["saved_note"]).read_text(encoding="utf-8")

    wrote = write_approved_file(str(tmp_path / "out.txt"), "approved")
    assert wrote["ok"] is True and (tmp_path / "out.txt").read_text(encoding="utf-8") == "approved"
    listing = list_dir_safe(str(tmp_path))
    assert listing["ok"] is True and "out.txt" in listing["entries"]
    assert list_dir_safe(str(tmp_path / "missing"))["ok"] is False

    ro = run_readonly_terminal("not-allowed")
    assert ro["ok"] is False
    dir_ro = run_readonly_terminal("dir", cwd=tmp_path)
    assert dir_ro["ok"] is True

    fake_proc = MagicMock(returncode=0, stdout="ok-out", stderr="")
    with (
        patch("sprite_core.system_tools.shutil.which", return_value="C:/bin/echo.exe"),
        patch("sprite_core.system_tools.subprocess.run", return_value=fake_proc),
    ):
        ap = run_approved_terminal("echo hi")
        assert ap["ok"] is True and ap["stdout"] == "ok-out"

    tel = get_system_telemetry(probe_network=False)
    assert "disk_free_gb" in tel and "ram_used_pct" in tel
    assert open_app("")["ok"] is False
    with patch("sprite_core.system_tools.open_url_action", return_value={"ok": True}):
        assert open_app("youtube")["ok"] is True
    with patch("sprite_core.system_tools.os.startfile", return_value=None):
        assert open_app("whatapp")["launched"] == "whatsapp"
        assert open_app("the whats app app")["launched"] == "whatsapp"
    with (
        patch("sprite_core.system_tools.os.startfile", side_effect=OSError("missing protocol")),
        patch("sprite_core.system_tools.open_url_action", return_value={"ok": True, "opened_url": "https://web.whatsapp.com"}),
    ):
        assert open_app("whatapp")["opened_url"] == "https://web.whatsapp.com"


@pytest.mark.asyncio
async def test_brain_fast_paths_hitl_and_llm_memory(tmp_path: Path) -> None:
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "mem.db")
    stub = _StubModel()
    rt.router.registries.models.register("ollama", stub)

    assert len(rt.skill_loader.tier0_index()) >= 13
    assert (await rt.brain.respond("can you here me?"))["tool"] == "presence_check"
    assert (await rt.brain.respond("what time is it"))["tool"] == "clock"

    with (
        patch("sprite_core.system_tools.os.startfile", return_value=None),
        patch("sprite_core.bootstrap_runtime.send_whatsapp_desktop", return_value={"ok": True, "sent": True}) as wa_mock,
    ):
        ask_wa = await rt.brain.respond("Uh open WhatsApp and text to Manju")
        assert ask_wa["tool"] == "whatsapp_ask_message"
        assert "Manju" in ask_wa["reply"]
        confirm_req = await rt.brain.respond("hello where are you what are you doing")
        assert confirm_req["tool"] == "whatsapp_confirm_send"
        assert confirm_req["pending_proposal"] is not None
        assert "hello where are you what are you doing" in confirm_req["reply"]
        sent = await rt.brain.respond("yes")
        assert sent["tool"] == "whatsapp_sent"
        wa_mock.assert_called_once()

    like_req = await rt.brain.respond("Text Topper Manju like hello.")
    assert like_req["tool"] == "whatsapp_confirm_send"
    assert like_req["pending_proposal"]["args"]["contact"] == "Topper Manju"
    assert like_req["pending_proposal"]["args"]["message"] == "hello."
    cancel = await rt.brain.respond("no")
    assert cancel["tool"] == "whatsapp_cancelled"

    calc_res = await rt.brain.respond("calculate 25 * 4")
    assert calc_res["tool"] == "calculator" and "100" in calc_res["reply"]
    pct_res = await rt.brain.respond("what is 15 percent of 800")
    assert pct_res["tool"] == "calculator" and "120" in pct_res["reply"]

    from sprite_core.whatsapp_desktop import send_whatsapp_desktop

    assert send_whatsapp_desktop("Manju", "hello", dry_run=True)["dry_run"] is True
    assert send_whatsapp_desktop("", "hello", dry_run=True)["ok"] is False
    assert (await rt.brain.respond("my name is Sekhar"))["tool"] == "memory_remember"
    mem_reply = await rt.brain.respond("what do you remember")
    assert "Sekhar" in mem_reply["reply"]
    assert (await rt.brain.respond("remember likes pizza"))["tool"] == "memory_remember"
    assert "Removed" in (await rt.brain.respond("forget pizza"))["reply"]
    assert "indexed skills" in (await rt.brain.respond("list skills"))["reply"]
    assert "synced GitHub repos" in (await rt.brain.respond("now many you have"))["reply"]

    term_res = await rt.brain.respond("run terminal del temp.txt")
    assert term_res["pending_proposal"] is not None
    assert len(rt.router.pending_proposals()) == 1

    with patch("sprite_core.system_tools.webbrowser.open", return_value=True):
        assert (await rt.brain.respond("play lofi beats"))["tool"] == "youtube_play"
        assert (await rt.brain.respond("search google for python"))["tool"] == "web_search"
        assert (await rt.brain.respond("email boss@x.com subject Hi body Hello"))["tool"] == "gmail_draft"

    llm_res = await rt.brain.respond("tell me something cool")
    assert llm_res["ok"] is True
    assert llm_res["repo_mode"] == "all"
    assert llm_res["repos_used_count"] == rt.skill_loader.total_count()
    assert "ALL INDEXED REPOS & SKILLS" in stub.last_messages[0]["content"]
    assert stub.last_kwargs.get("num_ctx") == 2048
    assert "SAVE_MEMORY" not in llm_res["reply"]
    assert any(f["key"] == "favorite" for f in rt.memory.search_facts("web_slinging", user_id="owner"))

    # Adjustable modes: smart / pinned / off + persistence across restart
    rt.brain.set_repo_mode("smart")
    smart_res = await rt.brain.respond("zzzzqxjkv")
    assert smart_res["repo_mode"] == "smart" and smart_res["repos_used_count"] == 0
    rt.brain.set_repo_mode("pinned")
    assert (await rt.brain.respond("anything"))["repos_used_count"] == 0
    first_skill = rt.skill_loader.all_skills()[0]["name"]
    rt.brain.toggle_pin_repo(first_skill, pinned=True)
    pin_res = await rt.brain.respond("anything")
    assert pin_res["repos_used_count"] == 1 and first_skill in pin_res["deep_skills"]
    rt.brain.set_repo_mode("off")
    off_res = await rt.brain.respond("anything")
    assert off_res["repos_used_count"] == 0 and off_res["tool"] is None
    rt.brain.set_max_active_skills(12)
    rt.brain.set_num_ctx(4096)
    rt.brain.set_repo_mode("all")
    rt2 = bootstrap_runtime(load_settings(), db_path=tmp_path / "mem.db")
    assert rt2.brain.repo_mode == "all"
    assert rt2.brain.max_active_skills == 12
    assert rt2.brain.num_ctx == 4096
    assert first_skill.lower() in rt2.brain.pinned_repos
    rt2.memory.close()
    with pytest.raises(ValueError, match="repo_mode"):
        rt.brain.set_repo_mode("bad")
    with pytest.raises(ValueError, match="max_active_skills"):
        rt.brain.set_max_active_skills(0)
    with pytest.raises(ValueError, match="num_ctx"):
        rt.brain.set_num_ctx(1024)

    # Multi-model auto routing uses saved cloud adapters for heavy prompts & falls back cleanly
    class _CloudStub:
        def __init__(self, reply: str, fail: bool = False) -> None:
            self._reply = reply
            self._fail = fail

        def has_key(self) -> bool:
            return True

        async def generate(self, messages: list[dict[str, str]], **kwargs: object) -> str:
            if self._fail:
                raise RuntimeError("cloud_down")
            return self._reply

    rt.router.registries.models.register("gemini", _CloudStub("From Gemini!"))
    rt.router.registries.models.register("nvidia_nim", _CloudStub("From NVIDIA!"))
    rt.brain.set_mode("hybrid")
    rt.brain.set_model("auto")
    heavy = await rt.brain.respond("debug this python script please")
    assert heavy["model"] == "cloud:gemini" and heavy["reply"] == "From Gemini!"
    rt.brain.set_model("cloud:nvidia_nim")
    nv = await rt.brain.respond("hello")
    assert nv["model"] == "cloud:nvidia_nim" and nv["reply"] == "From NVIDIA!"
    rt.router.registries.models.register("nvidia_nim", _CloudStub("fail", fail=True))
    fb = await rt.brain.respond("hello")
    assert fb["model"] == "cloud:gemini"

    # Pasted GitHub URLs invoke repo_updater directly instead of hallucinating
    with patch.object(
        rt.repo_updater,
        "ingest_or_update",
        return_value={"ok": True, "action": "already_indexed", "repo": {"owner": "OpenHands", "repo": "OpenHands", "license": "MIT", "sha": "abc"}},
    ) as gh_mock:
        gh_res = await rt.brain.respond("add https://github.com/OpenHands/OpenHands.git")
        assert gh_res["tool"] == "repos_auto_ingest"
        assert "OpenHands/OpenHands" in gh_res["reply"]
        gh_mock.assert_called_once()

    # Real voice switching updates BOTH Duplex & edge-tts presets
    vl = await rt.brain.respond("list voices")
    assert vl["tool"] == "voice_list"
    vc1 = await rt.brain.respond("change your voice to jarvis")
    assert vc1["tool"] == "voice_changed"
    assert vc1["voice_change"]["gemini_voice"] == "Charon"
    assert vc1["voice_change"]["tts_profile"] == "en-GB-jarvis"
    vc2 = await rt.brain.respond("can you change your voice")
    assert vc2["tool"] == "voice_changed" and vc2["voice_change"]["preset"] != "ryan_charon"

    # Theme switching & WhatsApp search-only fast-path
    th = await rt.brain.respond("i need spiderman theme")
    assert th["tool"] == "theme_changed" and th["theme_change"] == "spiderman"
    with patch("sprite_core.bootstrap_runtime.search_whatsapp_contact", return_value={"ok": True, "searched": "Manjunath"}) as ws_mock:
        ws_res = await rt.brain.respond("search for Manjunath in WhatsApp")
        assert ws_res["tool"] == "whatsapp_search"
        ws_mock.assert_called_once_with("Manjunath", select_index=1, dry_run=False)

    await rt.router.kill("test")
    assert (await rt.brain.respond("hello"))["ok"] is False
    rt.router.reset_kill()
    rt.memory.close()


def test_enriched_server_routes_and_hitl_flow(tmp_path: Path) -> None:
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "srv.db")
    stub = _StubModel()
    rt.router.registries.models.register("ollama", stub)
    tok = secrets.token_urlsafe(12)
    app = create_app(rt.settings, runtime=rt, session_token=tok)
    client = TestClient(app)

    assert client.get("/api/v1/session").json()["token"] == tok
    health = client.get("/api/v1/health").json()
    assert health["skills_count"] >= 13 and health["repo_mode"] == "all" and health["num_ctx"] == 2048
    skills_resp = client.get("/api/v1/skills").json()
    assert skills_resp["total"] == len(skills_resp["skills"]) == health["skills_count"]
    assert client.get("/api/v1/memory").status_code == 200
    assert client.get("/api/v1/audit").status_code == 200
    assert client.get("/api/v1/telemetry").status_code == 200
    assert client.get("/api/v1/apps").status_code == 200

    hdr = {"Authorization": f"Bearer {tok}"}
    updated = client.post(
        "/api/v1/settings",
        json={
            "active_model": "qwen3.5:4b",
            "routing_mode": "offline",
            "repo_mode": "smart",
            "max_active_skills": 16,
            "num_ctx": 4096,
            "pinned_repos": ["browser-use"],
        },
        headers=hdr,
    ).json()
    assert updated["active_model"] == "qwen3.5:4b" and updated["repo_mode"] == "smart"
    assert updated["max_active_skills"] == 16 and updated["num_ctx"] == 4096
    assert updated["pinned_repos"] == ["browser-use"]
    assert client.post("/api/v1/settings", json={"routing_mode": "invalid"}, headers=hdr).status_code == 400
    assert client.post("/api/v1/settings", json={"repo_mode": "invalid"}, headers=hdr).status_code == 400
    assert client.post("/api/v1/settings", json={"num_ctx": 999}, headers=hdr).status_code == 400
    pin_resp = client.post("/api/v1/repos/pin", json={"repo": "OpenJarvis", "pinned": True}, headers=hdr).json()
    assert "openjarvis" in pin_resp["pinned_repos"]
    unpin_resp = client.post("/api/v1/repos/pin", json={"repo": "OpenJarvis", "pinned": False}, headers=hdr).json()
    assert "openjarvis" not in unpin_resp["pinned_repos"]
    assert client.post("/api/v1/memory", json={"category": "test", "key": "k1", "value": "v1"}, headers=hdr).json()["ok"] is True
    assert client.delete("/api/v1/memory/test/k1", headers=hdr).json()["ok"] is True

    chat_res = client.post("/api/v1/chat", json={"prompt": "run terminal remove old.log"}, headers=hdr).json()
    pid = chat_res["pending_proposal"]["proposal_id"]
    assert client.post("/api/v1/reject", json={"proposal_id": pid}, headers=hdr).json()["rejected"] == pid
    assert client.post("/api/v1/reject", json={"proposal_id": "missing"}, headers=hdr).status_code == 404

    chat2 = client.post("/api/v1/chat", json={"prompt": "run terminal whoami"}, headers=hdr).json()
    assert chat2["tool"] == "safe_terminal_read"

    assert client.post("/api/v1/kill", json={"reason": "test"}, headers=hdr).json()["killed"] is True
    assert client.post("/api/v1/resume", headers=hdr).json()["killed"] is False

    prop = rt.router.mcp.build_proposal("p-ap-1", "local", "write_approved_file", {"path": str(tmp_path / "x.txt"), "content": "ok"})
    rt.router.stage_proposal(prop)
    bad = ApprovalToken(
        proposal_id="p-ap-1",
        args_sha256="bad",
        approver_channel="ui",
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    assert client.post("/api/v1/approve", json={"proposal_id": "p-ap-1", "token": bad.model_dump(mode="json")}, headers=hdr).json()["status"] == "blocked"

    from sprite_core.voice_tts import clean_speech_text, resolve_voice

    assert clean_speech_text("Hello **Sprite**! 🕷️✨ https://example.com") == "Hello Sprite! link"
    assert resolve_voice("en-IN", "en-GB-jarvis") == "en-GB-RyanNeural"
    with patch("sprite_core.server.synthesize_mp3", return_value=b"ID3fake"):
        tts_resp = client.post("/api/v1/tts", json={"text": "Hello", "lang": "en-IN"})
        assert tts_resp.status_code == 200
        assert tts_resp.headers["content-type"].startswith("audio/mpeg")
    rt.memory.close()
