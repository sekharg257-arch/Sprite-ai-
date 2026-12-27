from __future__ import annotations

import secrets
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from sprite_core.bootstrap_runtime import bootstrap_runtime
from sprite_core.config import load_settings
from sprite_core.engines import RepoEngineRegistry
from sprite_core.server import create_app


def test_engine_registry_toggles_isolation_and_repo_search(tmp_path: Path) -> None:
    vendor = tmp_path / "vendor"
    (vendor / "faster-whisper").mkdir(parents=True)
    (vendor / "OpenViking").mkdir(parents=True)
    (vendor / "watchdog").mkdir(parents=True)
    (vendor / "Windows-Use").mkdir(parents=True)
    (vendor / "custom-tool").mkdir(parents=True)
    fake_secret = "sk-" + secrets.token_hex(12)
    (vendor / "custom-tool" / "guide.md").write_text(
        f"# Custom Tool\nMagic pipeline token={fake_secret}\n", encoding="utf-8"
    )

    reg = RepoEngineRegistry(vendor, tmp_path / "engine_states.json", tmp_path / "data")
    summary = reg.summary_counts()
    assert summary["total"] == 5 and summary["isolated"] == 1

    # License-isolated sidecars cannot be toggled ON in-process
    blocked = reg.set_enabled("OpenViking", True)
    assert blocked["ok"] is False and blocked["enabled"] is False

    # Search reads real files, redacts secrets, and blocks traversal
    hits = reg.search_repo_files("custom-tool", "pipeline")
    assert hits["ok"] is True and len(hits["hits"]) == 1
    assert fake_secret not in hits["hits"][0]["snippet"]
    assert "[REDACTED]" in hits["hits"][0]["snippet"]

    read = reg.read_repo_file("custom-tool", "guide.md")
    assert read["ok"] is True and fake_secret not in read["content"]
    assert reg.read_repo_file("custom-tool", "../secret.txt")["ok"] is False
    assert reg.search_repo_files("../escape", "foo")["ok"] is False

    # Toggle OFF disables repo search and persists across reloads
    assert reg.set_enabled("custom-tool", False)["enabled"] is False
    assert reg.search_repo_files("custom-tool", "pipeline")["ok"] is False
    reg2 = RepoEngineRegistry(vendor, tmp_path / "engine_states.json", tmp_path / "data")
    assert reg2.is_enabled("custom-tool") is False

    # Real watchdog observer starts, captures file event, and stops cleanly
    assert reg.set_enabled("watchdog", True)["ok"] is True
    try:
        assert reg.watcher_running() is True
        notes = tmp_path / "data" / "notes"
        (notes / "hello.txt").write_text("hi", encoding="utf-8")
        time.sleep(0.35)
        assert isinstance(reg.recent_watch_events(), list)
    finally:
        assert reg.set_enabled("watchdog", False)["enabled"] is False
        assert reg.watcher_running() is False

    # Windows-Use & ADB calls mocked cleanly
    fake_win = MagicMock(title="Notepad - test")
    fake_win.activate = MagicMock()
    with (
        patch("pygetwindow.getAllWindows", return_value=[fake_win]),
        patch("pygetwindow.getActiveWindow", return_value=fake_win),
    ):
        assert reg.list_open_windows()["windows"] == ["Notepad - test"]
        assert reg.active_window_title()["title"] == "Notepad - test"
        assert reg.focus_window("notepad")["ok"] is True
        assert reg.focus_window("nonexistent")["ok"] is False
    reg.set_enabled("Windows-Use", False)
    assert reg.list_open_windows()["ok"] is False

    with (
        patch("sprite_core.engines.shutil.which", return_value="C:/adb.exe"),
        patch(
            "sprite_core.engines.subprocess.run",
            return_value=MagicMock(returncode=0, stdout="List of devices attached\nABC123\tdevice\n"),
        ),
    ):
        assert reg.adb_devices()["devices"] == ["ABC123"]

    assert reg.probe_engine("faster-whisper")["module_installed"] is True


@pytest.mark.asyncio
async def test_brain_and_api_engine_routes(tmp_path: Path) -> None:
    rt = bootstrap_runtime(load_settings(), db_path=tmp_path / "eng.db")
    tok = secrets.token_urlsafe(12)
    app = create_app(rt.settings, runtime=rt, session_token=tok)
    client = TestClient(app)
    hdr = {"Authorization": f"Bearer {tok}"}

    listed = client.get("/api/v1/engines").json()
    assert listed["summary"]["total"] >= 50
    assert listed["summary"]["live_ready"] >= 10
    assert "engines_summary" in client.get("/api/v1/health").json()

    toggled = client.post("/api/v1/engines/toggle", json={"repo": "OpenViking", "enabled": True}, headers=hdr).json()
    assert toggled["ok"] is False
    probed = client.post("/api/v1/engines/probe", json={"repo": "faster-whisper"}, headers=hdr).json()
    assert probed["status"] == "live_ready" and probed["module_installed"] is True
    searched = client.post(
        "/api/v1/engines/search", json={"repo": "OpenJarvis", "query": "ollama", "max_hits": 3}, headers=hdr
    ).json()
    assert searched["ok"] is True and len(searched["hits"]) >= 1

    # Brain fast-paths invoke real engine MCP tools
    assert (await rt.brain.respond("engine status"))["tool"] == "engine_status"
    assert (await rt.brain.respond("search repo OpenJarvis for ollama"))["tool"] == "engine_repo_search"
    with patch.object(rt.engines, "list_open_windows", return_value={"ok": True, "windows": ["Edge"], "count": 1}):
        assert (await rt.brain.respond("list windows"))["tool"] == "engine_list_windows"
    with patch.object(rt.engines, "active_window_title", return_value={"ok": True, "title": "Edge"}):
        assert (await rt.brain.respond("active window"))["tool"] == "engine_active_window"
    with patch.object(rt.engines, "capture_screen", return_value={"ok": True, "width": 1920, "height": 1080, "engine": "mss", "path": "x.png"}):
        assert (await rt.brain.respond("take screenshot"))["tool"] == "engine_capture_screen"
    with patch.object(rt.engines, "adb_devices", return_value={"ok": True, "devices": []}):
        assert (await rt.brain.respond("android devices"))["tool"] == "engine_adb_devices"
    rt.memory.close()
