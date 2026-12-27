from __future__ import annotations

import sqlite3
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
for sub in ("01_core", "05_memory_and_context", "11_skills_registry"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from sprite_core.engines import ENGINE_SPECS, EngineSpec, RepoEngineRegistry, _module_available  # noqa: E402
from sprite_core.repo_updater import (  # noqa: E402
    RepoUpdater,
    _detect_stack,
    _extract_readme_summary,
    detect_license_warning,
    parse_github_url,
)
from sprite_memory.store import ThreeTierMemory  # noqa: E402


def _make_conn(tmp_path: Path) -> tuple[ThreeTierMemory, sqlite3.Connection]:
    mem = ThreeTierMemory(tmp_path / "repo_test.db")
    return mem, mem.conn


def test_engine_registry_status_and_state_edge_cases(tmp_path: Path) -> None:
    assert _module_available(None) is False
    vendor = tmp_path / "vendor"
    state_path = tmp_path / "states.json"
    data_dir = tmp_path / "data"

    # Invalid JSON and non-dict JSON are ignored gracefully
    state_path.write_text("{broken", encoding="utf-8")
    reg = RepoEngineRegistry(vendor, state_path, data_dir)
    assert reg._states == {}
    state_path.write_text('["not", "a", "dict"]', encoding="utf-8")
    assert RepoEngineRegistry(vendor, state_path, data_dir)._states == {}

    # Missing vendor_root falls back to ENGINE_SPECS discovery
    names = reg._discover_repo_names()
    assert len(names) == len(ENGINE_SPECS)

    # Exercise every _compute_status branch
    with (
        patch("sprite_core.engines._module_available", return_value=False),
        patch("sprite_core.engines.shutil.which", return_value=None),
    ):
        assert reg._compute_status(EngineSpec("a", "x", "", "license_isolated", license_note="AGPLv3")) == "license_isolated"
        assert reg._compute_status(EngineSpec("b", "x", "", "needs_gpu_24gb")) == "needs_gpu_24gb"
        assert reg._compute_status(EngineSpec("c", "x", "", "active_builtin")) == "active_builtin"
        assert reg._compute_status(EngineSpec("d", "x", "", "wired_live")) == "live_ready"
        assert reg._compute_status(EngineSpec("e", "x", "", "wired_live", module_check="m")) == "needs_install"
        assert reg._compute_status(EngineSpec("f", "x", "", "needs_binary", binary_check="bin")) == "needs_binary"
        assert reg._compute_status(EngineSpec("g", "x", "", "optional_agent", module_check="m")) == "needs_install"
        assert reg._compute_status(EngineSpec("h", "x", "", "searchable_repo")) == "searchable"
        assert reg._compute_status(EngineSpec("i", "x", "", "python_mismatch", module_check="m")) in {"python_mismatch", "needs_install"}

    with (
        patch("sprite_core.engines._module_available", return_value=True),
        patch("sprite_core.engines.shutil.which", return_value="/usr/bin/tool"),
    ):
        assert reg._compute_status(EngineSpec("e", "x", "", "wired_live", module_check="m")) == "live_ready"
        assert reg._compute_status(EngineSpec("e2", "x", "", "wired_live", binary_check="bin")) == "live_ready"
        assert reg._compute_status(EngineSpec("f", "x", "", "needs_binary", binary_check="bin")) == "live_ready"
        assert reg._compute_status(EngineSpec("g", "x", "", "optional_agent", module_check="m")) == "live_ready"

    summary = reg.summary_counts()
    assert summary["total"] == len(ENGINE_SPECS)


def test_engine_registry_search_read_traversal_and_fts_fallback(tmp_path: Path) -> None:
    vendor = tmp_path / "vendor"
    repo = vendor / "DemoRepo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text("alpha secret", encoding="utf-8")
    (repo / "README.md").write_text("Alpha beta pipeline token=sk-FakeSecret1234567890", encoding="utf-8")
    (repo / "binary.bin").write_bytes(b"\x00\x01alpha")
    (repo / "huge.txt").write_text("alpha", encoding="utf-8")
    (vendor / "Other").mkdir()

    fake_fts = MagicMock()
    fake_fts.search.return_value = {"ok": True, "elapsed_ms": 1.2, "hits": [{"file": "README.md", "snippet": "fts hit"}]}
    reg = RepoEngineRegistry(vendor, tmp_path / "states.json", tmp_path / "data", repo_index=fake_fts)

    # FTS5 hit branch
    res_fts = reg.search_repo_files("demorepo", "alpha")
    assert res_fts["ok"] is True and res_fts["source"] == "fts5"

    # FTS5 exception falls back to disk scan and skips .git / binary / oversized files
    fake_fts.search.side_effect = RuntimeError("fts down")
    with patch("sprite_core.engines._MAX_FILE_BYTES", 2):
        res_tiny = reg.search_repo_files("DemoRepo", "alpha")
        assert res_tiny["ok"] is True and res_tiny["hits"] == []

    res_disk = reg.search_repo_files("DemoRepo", "alpha")
    assert res_disk["ok"] is True and len(res_disk["hits"]) == 2
    assert any("[REDACTED]" in h["snippet"] for h in res_disk["hits"])

    # Query/path/repo validation
    assert reg.search_repo_files("DemoRepo", "a")["error"] == "empty_search_query"
    assert reg.search_repo_files("missing", "alpha")["ok"] is False
    assert reg.search_repo_files("../bad", "alpha")["ok"] is False
    assert reg._resolve_repo_dir("") is None
    assert reg._resolve_repo_dir("a/b") is None
    assert reg._resolve_repo_dir("a\\b") is None
    assert reg._quick_file_count(repo, cap=1) == 1

    # Read traversal, missing, and valid read
    assert reg.read_repo_file("missing", "README.md")["ok"] is False
    assert reg.read_repo_file("DemoRepo", "../../outside.txt")["ok"] is False
    assert reg.read_repo_file("DemoRepo", "nonexistent.md")["ok"] is False
    read_ok = reg.read_repo_file("DemoRepo", "README.md", max_chars=200)
    assert read_ok["ok"] is True and read_ok["file"] == "README.md"
    assert "[REDACTED]" in read_ok["content"]

    reg.set_enabled("DemoRepo", False)
    assert reg.read_repo_file("DemoRepo", "README.md")["error"] == "engine_disabled:DemoRepo"
    assert reg.search_repo_files("DemoRepo", "alpha")["error"] == "engine_disabled:DemoRepo"


def test_engine_registry_watchers_windows_capture_adb_whisper_probe(tmp_path: Path) -> None:
    vendor = tmp_path / "vendor"
    (vendor / "watchdog").mkdir(parents=True)
    (vendor / "Windows-Use").mkdir(parents=True)
    (vendor / "scrcpy").mkdir(parents=True)
    (vendor / "pyauto-desktop").mkdir(parents=True)
    reg = RepoEngineRegistry(vendor, tmp_path / "states.json", tmp_path / "data")

    # Watchdog disabled / missing module
    reg._states["watchdog"] = False
    assert reg.start_watcher()["error"] == "watchdog_disabled"
    reg._states["watchdog"] = True
    with patch("sprite_core.engines._module_available", return_value=False):
        assert reg.start_watcher()["error"] == "watchdog_not_installed"

    # Mocked watchdog observer start / already running / event capture / stop
    fake_obs = MagicMock()
    fake_obs.is_alive.return_value = True
    captured_handler = {}

    def _schedule(handler, path, recursive=True):
        captured_handler["h"] = handler

    fake_obs.schedule.side_effect = _schedule
    fake_events = types.SimpleNamespace(FileSystemEventHandler=object)
    fake_observers = types.SimpleNamespace(Observer=lambda: fake_obs)
    with (
        patch("sprite_core.engines._module_available", return_value=True),
        patch.dict(sys.modules, {"watchdog.events": fake_events, "watchdog.observers": fake_observers}),
    ):
        assert reg.start_watcher(tmp_path / "watch")["running"] is True
        assert reg.start_watcher(tmp_path / "watch")["running"] is True
        captured_handler["h"].on_any_event(types.SimpleNamespace(is_directory=True, event_type="created", src_path="d"))
        captured_handler["h"].on_any_event(types.SimpleNamespace(is_directory=False, event_type="modified", src_path="f.txt"))
        assert len(reg.recent_watch_events()) == 1
        assert reg.stop_watcher()["running"] is False

    # Windows-Use branches
    with patch("sprite_core.engines._module_available", return_value=False):
        assert reg.list_open_windows()["error"] == "pygetwindow_not_installed"
        assert reg.active_window_title()["error"] == "pygetwindow_not_installed"
        assert reg.focus_window("notepad")["error"] == "pygetwindow_not_installed"
    assert reg.focus_window("   ")["error"] == "empty_window_query"

    err_win = MagicMock(title="SecretApp")
    err_win.activate.side_effect = RuntimeError("fail token=sk-FakeSecret1234567890")
    fake_gw = types.SimpleNamespace(getAllWindows=lambda: [err_win], getActiveWindow=lambda: None)
    with (
        patch("sprite_core.engines._module_available", return_value=True),
        patch.dict(sys.modules, {"pygetwindow": fake_gw}),
    ):
        assert reg.active_window_title()["title"] == ""
        focused = reg.focus_window("secretapp")
        assert focused["ok"] is False and "[REDACTED]" in focused["error"]

    reg._states["windows-use"] = False
    assert reg.active_window_title()["error"] == "windows_use_disabled"
    assert reg.focus_window("x")["error"] == "windows_use_disabled"

    # capture_screen: mss, pillow fallback, and all disabled
    fake_img = MagicMock(width=800, height=600, size=(800, 600), rgb=b"\x00" * 10)
    fake_sct = MagicMock()
    fake_sct.__enter__.return_value = fake_sct
    fake_sct.monitors = [{"left": 0}, {"left": 0}]
    fake_sct.grab.return_value = fake_img
    fake_mss_tools = MagicMock()
    fake_mss_tools.to_png.side_effect = lambda rgb, size, output: Path(output).write_bytes(b"png")
    fake_mss = types.SimpleNamespace(mss=lambda: fake_sct, tools=fake_mss_tools)
    with (
        patch("sprite_core.engines._module_available", return_value=True),
        patch.dict(sys.modules, {"mss": fake_mss, "mss.tools": fake_mss_tools}),
    ):
        cap = reg.capture_screen()
        assert cap["ok"] is True and cap["engine"] == "mss"

    fake_pil_img = MagicMock(width=640, height=480)
    fake_pil_grab = types.SimpleNamespace(grab=lambda: fake_pil_img)
    fake_pil = types.SimpleNamespace(ImageGrab=fake_pil_grab)
    with (
        patch("sprite_core.engines._module_available", return_value=False),
        patch.dict(sys.modules, {"PIL": fake_pil, "PIL.ImageGrab": fake_pil_grab}),
    ):
        cap2 = reg.capture_screen()
        assert cap2["ok"] is True and cap2["engine"] == "pillow"

    reg._states["pyauto-desktop"] = False
    reg._states["deskdive"] = False
    assert reg.capture_screen()["error"] == "desktop_capture_disabled"

    # ADB branches
    with patch("sprite_core.engines.shutil.which", return_value=None):
        assert reg.adb_devices()["error"] == "adb_not_installed"
    reg._states["scrcpy"] = False
    assert reg.adb_devices()["error"] == "android_bridge_disabled"

    # whisper_transcribe_file branches
    reg._states["faster-whisper"] = False
    assert reg.whisper_transcribe_file("a.wav")["error"] == "faster_whisper_disabled"
    reg._states["faster-whisper"] = True
    with patch("sprite_core.engines._module_available", return_value=False):
        assert reg.whisper_transcribe_file("a.wav")["error"] == "faster_whisper_not_installed"
    audio = tmp_path / "sample.wav"
    with patch("sprite_core.engines._module_available", return_value=True):
        assert reg.whisper_transcribe_file(str(audio))["error"] == "audio_file_not_found"
    audio.write_bytes(b"RIFF")
    fake_model = MagicMock()
    fake_model.transcribe.return_value = ([types.SimpleNamespace(text="hello"), types.SimpleNamespace(text="world")], types.SimpleNamespace(language="en"))
    fake_fw = types.SimpleNamespace(WhisperModel=lambda *a, **kw: fake_model)
    with (
        patch("sprite_core.engines._module_available", return_value=True),
        patch.dict(sys.modules, {"faster_whisper": fake_fw}),
    ):
        tr = reg.whisper_transcribe_file(str(audio))
        assert tr["ok"] is True and tr["text"] == "hello world"

    # probe_engine branches
    reg._states["windows-use"] = True
    reg._states["scrcpy"] = True
    fake_pyauto = types.SimpleNamespace(size=lambda: types.SimpleNamespace(width=1920, height=1080))
    with (
        patch("sprite_core.engines._module_available", return_value=True),
        patch("sprite_core.engines.shutil.which", return_value="C:/adb.exe"),
        patch.dict(sys.modules, {"pygetwindow": fake_gw, "pyautogui": fake_pyauto}),
        patch("sprite_core.engines.subprocess.run", return_value=MagicMock(returncode=0, stdout="List\nDEV1\tdevice\n")),
    ):
        assert "live_check" in reg.probe_engine("windows-use")
        assert "live_check" in reg.probe_engine("watchdog")
        assert reg.probe_engine("scrcpy")["live_check"]["devices"] == ["DEV1"]
        assert reg.probe_engine("pyauto-desktop")["live_check"]["screen"] == "1920x1080"


def test_repo_updater_helpers_manifest_sync_and_ingest(tmp_path: Path) -> None:
    # parse_github_url
    assert parse_github_url("https://github.com/openai/whisper") == ("openai", "whisper", "https://github.com/openai/whisper.git")
    assert parse_github_url("https://github.com/openai/whisper.git/") == ("openai", "whisper", "https://github.com/openai/whisper.git")
    with pytest.raises(ValueError):
        parse_github_url("http://github.com/openai/whisper")
    with pytest.raises(ValueError):
        parse_github_url("https://evil.com/openai/whisper")
    with pytest.raises(ValueError):
        parse_github_url("https://github.com/a..b/repo")

    # detect_license_warning
    r_agpl = tmp_path / "lic_agpl"
    r_agpl.mkdir()
    (r_agpl / "LICENSE").write_text("GNU AFFERO GENERAL PUBLIC LICENSE\n", encoding="utf-8")
    assert detect_license_warning(r_agpl)[1] is True

    r_apache = tmp_path / "lic_apache"
    r_apache.mkdir()
    (r_apache / "LICENSE.txt").write_text("Apache License Version 2.0", encoding="utf-8")
    assert detect_license_warning(r_apache) == ("Apache-2.0", False)

    r_mit = tmp_path / "lic_mit"
    r_mit.mkdir()
    (r_mit / "LICENSE.md").write_text("MIT License\nPermission is hereby granted", encoding="utf-8")
    assert detect_license_warning(r_mit) == ("MIT", False)

    r_other = tmp_path / "lic_other"
    r_other.mkdir()
    (r_other / "COPYING").write_text("Custom proprietary terms", encoding="utf-8")
    assert detect_license_warning(r_other) == ("COPYING", False)

    r_none = tmp_path / "lic_none"
    r_none.mkdir()
    assert detect_license_warning(r_none) == ("unknown", False)

    # _detect_stack
    r_stack = tmp_path / "stack"
    r_stack.mkdir()
    assert _detect_stack(r_stack) == ["Docs/Reference"]
    for fn in ("Cargo.toml", "pyproject.toml", "package.json", "Dockerfile"):
        (r_stack / fn).write_text("", encoding="utf-8")
    assert set(_detect_stack(r_stack)) == {"Rust", "Python", "Node/TypeScript", "Docker"}

    # _extract_readme_summary
    assert _extract_readme_summary(r_none) == ("", "")
    (r_stack / "README.md").write_text(
        "<!-- comment -->\n<h1>Title</h1>\n![badge](https://img.example/b.svg)\n"
        "[Docs](https://example.com) amazing toolkit token=sk-FakeSecret1234567890\n"
        "```py\nignored code block\n```\nhttp://skipme.example\n",
        encoding="utf-8",
    )
    short, full = _extract_readme_summary(r_stack)
    assert "amazing toolkit" in short and "[REDACTED]" in full and "ignored code block" not in full

    # RepoUpdater workflows
    vendor = tmp_path / "vendor"
    skills = tmp_path / "skills"
    manifest = tmp_path / "manifest.json"
    updater = RepoUpdater(vendor, skills, manifest)
    assert updater.list_ingested() == []
    manifest.write_text("{bad", encoding="utf-8")
    assert updater.list_ingested() == []

    mem, conn = _make_conn(tmp_path)
    try:
        def _fake_git(cmd, **kwargs):
            if "clone" in cmd:
                dest = Path(cmd[-1])
                (dest / ".git").mkdir(parents=True, exist_ok=True)
                (dest / "LICENSE").write_text("MIT License", encoding="utf-8")
                (dest / "README.md").write_text("Useful sample library for indexing tests.", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if "rev-parse" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="abc1234\n", stderr="")
            if "pull" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="Already up to date.", stderr="")
            if "remote" in cmd:
                repo_dir = Path(cmd[2])
                if repo_dir.name == "local-repo":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/org/synced-repo.git\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("sprite_core.repo_updater.shutil.which", return_value=None):
            assert updater.ingest_or_update("https://github.com/org/sample", conn)["error"] == "git_not_installed"
            assert updater.sync_vendor_dir(conn)["ok"] is False

        with (
            patch("sprite_core.repo_updater.shutil.which", return_value="git"),
            patch("sprite_core.repo_updater.shutil.disk_usage", return_value=MagicMock(free=1 * 1024**3)),
        ):
            low = updater.ingest_or_update("https://github.com/org/sample", conn)
            assert low["ok"] is False and "low_disk_space" in low["error"]

        with (
            patch("sprite_core.repo_updater.shutil.which", return_value="git"),
            patch("sprite_core.repo_updater.shutil.disk_usage", return_value=MagicMock(free=50 * 1024**3)),
            patch("sprite_core.repo_updater.subprocess.run", side_effect=_fake_git),
        ):
            cloned = updater.ingest_or_update("https://github.com/org/sample", conn)
            assert cloned["ok"] is True and cloned["repo"]["action"] == "cloned"
            dup = updater.ingest_or_update("https://github.com/org/sample", conn)
            assert dup["duplicate_skipped"] is True and dup["action"] == "already_indexed"
            pulled = updater.ingest_or_update("https://github.com/org/sample", conn, force_pull=True)
            assert pulled["ok"] is True and pulled["repo"]["action"] == "updated"

            # Sync discovers both github and local git folders, skips non-git folder
            for name in ("synced-repo", "local-repo"):
                (vendor / name / ".git").mkdir(parents=True)
            (vendor / "not-a-repo").mkdir()
            synced = updater.sync_vendor_dir(conn)
            assert synced["ok"] is True and synced["synced_new"] == 2

            # Refresh skill pointers offline (skipping entry whose folder vanished)
            items = updater.list_ingested()
            items.append({"repo": "gone-repo"})
            updater._save_manifest(items)
            refreshed = updater.refresh_all_skill_pointers(conn)
            assert refreshed["ok"] is True and refreshed["refreshed"] == 3

            # update_all updates only https://github.com entries
            upd_all = updater.update_all(conn)
            assert upd_all["ok"] is True and upd_all["total"] == 2 and upd_all["updated"] == 2

        # Clone failure redacts secrets
        fail_proc = subprocess.CompletedProcess(["git"], 1, stdout="", stderr="auth error sk-FakeSecret1234567890")
        with (
            patch("sprite_core.repo_updater.shutil.which", return_value="git"),
            patch("sprite_core.repo_updater.shutil.disk_usage", return_value=MagicMock(free=50 * 1024**3)),
            patch("sprite_core.repo_updater.subprocess.run", return_value=fail_proc),
        ):
            failed = updater.ingest_or_update("https://github.com/org/broken-repo", conn)
            assert failed["ok"] is False and "[REDACTED]" in failed["error"]
    finally:
        mem.close()
