from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
for sub in ("01_core", "02_models", "05_memory_and_context", "11_skills_registry"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

from sprite_core.self_dev import SelfDevAgent  # noqa: E402
from sprite_core.self_heal import (  # noqa: E402
    SelfHealEngine,
    extract_error_location,
    normalize_error_signature,
)


class _FakeEngines:
    def list_engines(self) -> list[dict[str, Any]]:
        return [
            {"repo": "public-apis", "enabled": True},
            {"repo": "hermes-agent-self-evolution", "enabled": True},
        ]

    def search_repo_files(self, repo_name: str, query: str, *, max_hits: int = 10) -> dict[str, Any]:
        return {
            "ok": True,
            "hits": [{"file": f"{repo_name}/README.md", "snippet": f"match for {query} in {repo_name}"}],
        }


class _FakeAdapter:
    def __init__(self, payload: str) -> None:
        self.payload = payload

    async def generate(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        return self.payload


def test_signature_normalizes_addresses_and_redacts_secrets() -> None:
    fake_sk = "sk-" + "TestSecretValue1234567890"
    a = normalize_error_signature("RuntimeError", "01_core/a.py", 10, f"bad obj 0x7ff123 key={fake_sk}")
    b = normalize_error_signature("RuntimeError", "01_core/a.py", 10, f"bad obj 0x9ab999 key={fake_sk}")
    assert a == b
    assert len(a) == 16


def test_circuit_breaker_blocks_repeated_loops(tmp_path: Path) -> None:
    engine = SelfHealEngine(ROOT, tmp_path)
    engine.cooldown_s = 0.0
    engine.max_attempts_per_hour = 2
    assert engine._check_breaker("sig-1") is True
    assert engine._check_breaker("sig-1") is True
    assert engine._check_breaker("sig-1") is False


@pytest.mark.asyncio
async def test_protected_file_is_never_auto_edited(tmp_path: Path) -> None:
    sd = SelfDevAgent(tmp_path, tmp_path / "backups")
    protected = tmp_path / "01_core" / "sprite_core" / "self_heal.py"
    protected.parent.mkdir(parents=True)
    protected.write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Protected security path"):
        sd._validate_target("01_core/sprite_core/self_heal.py")


@pytest.mark.asyncio
async def test_diagnose_grounds_across_repos_and_gracefully_skips_vision(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("def run():\n    return 1 / 0\n", encoding="utf-8")
    sd = SelfDevAgent(tmp_path, tmp_path / "backups")
    engine = SelfHealEngine(tmp_path, tmp_path / "data", self_dev=sd, engines=_FakeEngines())
    engine.cooldown_s = 0.0

    try:
        code = compile("def boom():\n    raise ValueError('bad api response')\nboom()\n", str(target), "exec")
        exec(code, {})  # noqa: S102
    except ValueError as exc:
        rel, ln = extract_error_location(exc, tmp_path)
        assert rel == "app.py"
        assert ln == 2
        patch_json = '{"summary":"guard divide","target":"return 1 / 0","replacement":"return 0"}'
        res = await engine.diagnose_and_stage_fix(
            exc,
            adapter=_FakeAdapter(patch_json),
            use_vision=True,
        )
    assert res["ok"] is True
    assert "hermes-agent-self-evolution" in res["references"]["repos_checked"]
    assert "public-apis" in res["references"]["repos_checked"]
    assert res["vision"]["ok"] is False
    assert res["status"] == "draft_staged_awaiting_approval"
    assert res["applied"] is False


@pytest.mark.asyncio
async def test_auto_apply_rolls_back_on_broken_patch(tmp_path: Path) -> None:
    target = tmp_path / "demo.py"
    original = "def greet() -> str:\n    return 'hi'\n"
    target.write_text(original, encoding="utf-8")
    sd = SelfDevAgent(tmp_path, tmp_path / "backups")
    engine = SelfHealEngine(tmp_path, tmp_path / "data", self_dev=sd, engines=_FakeEngines())
    engine.configure(auto_apply_code_patches=True, vision_diagnostics=False)
    engine.cooldown_s = 0.0

    try:
        code = compile("raise RuntimeError('demo broken')\n", str(target), "exec")
        exec(code, {})  # noqa: S102
    except RuntimeError as exc:
        bad_patch = '{"summary":"broken syntax","target":"return \'hi\'","replacement":"return (unclosed"}'
        res = await engine.diagnose_and_stage_fix(exc, adapter=_FakeAdapter(bad_patch), use_vision=False)

    assert res["applied"] is False
    assert res["rolled_back"] is True
    assert res["status"] == "auto_rolled_back"
    assert target.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_runtime_heal_restarts_ollama_hook(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = SelfHealEngine(ROOT, tmp_path)

    async def _fake_restart() -> dict[str, Any]:
        return {"ok": True, "action": "ollama_restarted_gpu0"}

    monkeypatch.setattr(engine, "_restart_ollama_gpu0", _fake_restart)
    res = await engine.recover_runtime(ConnectionError("All connection attempts failed to 127.0.0.1:11434"))
    assert res["recovered"] is True
    assert res["retry_recommended"] is True
    assert "ollama_restarted_gpu0" in res["actions"]


@pytest.mark.asyncio
async def test_config_persistence_incident_and_runtime_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakeGestures:
        def __init__(self) -> None:
            self.stopped = False

        def stop(self) -> None:
            self.stopped = True

    class _FakeVault:
        def get_secret(self, name: str) -> str | None:
            return "fake-key-for-test" if name == "GEMINI_API_KEY" else None

    gest = _FakeGestures()
    engine = SelfHealEngine(tmp_path, tmp_path / "data", vault=_FakeVault(), gestures=gest)
    st = engine.configure(auto_runtime_heal=True, auto_apply_code_patches=True, vision_diagnostics=True, max_attempts_per_hour=3)
    assert st["vision_ready"] is True
    assert st["max_attempts_per_hour"] == 3

    reloaded = SelfHealEngine(tmp_path, tmp_path / "data")
    assert reloaded.auto_apply_code_patches is True
    assert reloaded.max_attempts_per_hour == 3

    cam_res = await engine.recover_runtime("cv2 camera frame_read error")
    assert gest.stopped is True
    assert "released_camera_lock" in cam_res["actions"]

    rl_res = await engine.recover_runtime("HTTP 429 rate limit timed out")
    assert rl_res["retry_recommended"] is True
    assert "transient_backoff_retry" in rl_res["actions"]

    inc = engine.record_incident(ValueError("oops 0x1234"), context="http:/api/v1/test")
    assert inc["exc_type"] == "ValueError"
    assert len(engine.history(limit=10)) >= 3

    async def _fake_see(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "description": "Red toast error visible"}

    monkeypatch.setattr("sprite_core.self_heal.see_and_describe", _fake_see)
    vis = await engine.diagnose_with_vision("check toast")
    assert vis["ok"] is True
    assert "Red toast" in vis["description"]

    # Circuit breaker / protected path inside diagnose_and_stage_fix
    sd = SelfDevAgent(tmp_path, tmp_path / "backups")
    prot = tmp_path / "01_core" / "sprite_core" / "policy.py"
    prot.parent.mkdir(parents=True)
    prot.write_text("x = 1\n", encoding="utf-8")
    engine2 = SelfHealEngine(tmp_path, tmp_path / "data2", self_dev=sd, engines=_FakeEngines())
    engine2.cooldown_s = 0.0
    try:
        exec(compile("raise RuntimeError('blocked')\n", str(prot), "exec"), {})  # noqa: S102
    except RuntimeError as exc:
        skipped = await engine2.diagnose_and_stage_fix(exc, adapter=_FakeAdapter("{}"), use_vision=False)
    assert skipped["status"] == "protected_path_skipped"

    # Disabled runtime heal path
    engine.configure(auto_runtime_heal=False, vision_diagnostics=False)
    assert (await engine.recover_runtime("ollama down"))["actions"] == ["runtime_heal_disabled"]
    assert (await engine.diagnose_with_vision())["skipped"] == "vision_diagnostics_disabled"


@pytest.mark.asyncio
async def test_self_heal_config_ollama_restart_reindex_and_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from sprite_core.self_heal import _extract_search_terms, _find_ollama_binary

    # Corrupt / non-dict config and log files are handled gracefully
    data_dir = tmp_path / "heal_data"
    data_dir.mkdir(parents=True)
    (data_dir / "self_heal_config.json").write_text("{bad json", encoding="utf-8")
    (data_dir / "self_heal_log.json").write_text('{"not":"a list"}', encoding="utf-8")
    engine = SelfHealEngine(tmp_path, data_dir)
    assert engine.auto_runtime_heal is True
    assert engine.history() == []

    (data_dir / "self_heal_config.json").write_text('["not","dict"]', encoding="utf-8")
    engine_non_dict = SelfHealEngine(tmp_path, data_dir)
    assert engine_non_dict.max_attempts_per_hour == 2

    # Stop-word-only search falls back to default query
    assert _extract_search_terms("Error", "the and for with", "") == "retry error handling"

    # _find_ollama_binary covers PATH, default candidate, and missing
    monkeypatch.setattr("sprite_core.self_heal.shutil.which", lambda _b: "C:/Ollama/ollama.exe")
    assert _find_ollama_binary() == "C:/Ollama/ollama.exe"
    fake_bin = tmp_path / "ollama.exe"
    fake_bin.write_bytes(b"mz")
    monkeypatch.setattr("sprite_core.self_heal.shutil.which", lambda _b: None)
    monkeypatch.setattr("sprite_core.self_heal._DEFAULT_OLLAMA_PATHS", (fake_bin,))
    assert _find_ollama_binary() == str(fake_bin)
    monkeypatch.setattr("sprite_core.self_heal._DEFAULT_OLLAMA_PATHS", (tmp_path / "missing.exe",))
    assert _find_ollama_binary() is None

    # _ollama_alive covers 200 and exception
    monkeypatch.setattr("sprite_core.self_heal.httpx.get", lambda *a, **kw: MagicMock(status_code=200))
    assert engine._ollama_alive() is True
    assert (await engine._restart_ollama_gpu0())["action"] == "ollama_already_up"

    def _boom_get(*a: Any, **kw: Any) -> Any:
        raise ConnectionError("offline")

    monkeypatch.setattr("sprite_core.self_heal.httpx.get", _boom_get)
    assert engine._ollama_alive() is False

    # _restart_ollama_gpu0: binary missing, Popen failure, timeout, cooldown, and success
    engine._last_ollama_restart = 0.0
    assert (await engine._restart_ollama_gpu0())["action"] == "ollama_binary_missing"

    monkeypatch.setattr("sprite_core.self_heal._find_ollama_binary", lambda: "ollama")
    monkeypatch.setattr("sprite_core.self_heal.subprocess.Popen", MagicMock(side_effect=OSError("spawn err")))
    assert (await engine._restart_ollama_gpu0())["action"] == "ollama_spawn_failed"

    # Cooldown triggered immediately after spawn attempt
    assert (await engine._restart_ollama_gpu0())["action"] == "ollama_restart_cooldown"

    # Timeout path
    engine._last_ollama_restart = 0.0
    monkeypatch.setattr("sprite_core.self_heal.subprocess.Popen", MagicMock())

    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr("sprite_core.self_heal.asyncio.sleep", _no_sleep)
    assert (await engine._restart_ollama_gpu0())["action"] == "ollama_restart_timeout"

    # Success after polling
    engine._last_ollama_restart = 0.0
    states = iter([False, False, True])
    monkeypatch.setattr(engine, "_ollama_alive", lambda: next(states))
    assert (await engine._restart_ollama_gpu0())["action"] == "ollama_restarted_gpu0"

    # recover_runtime: HTTP 400 compaction, DB/skills reindex success & failure, camera release failure
    http400 = await engine.recover_runtime("HTTP 400 prompt longer than the context length")
    assert http400["retry_recommended"] is True
    assert "prompt_compaction_recommended" in http400["actions"]

    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    fake_mem = MagicMock()
    engine.memory = fake_mem
    engine.skills_dir = skills_dir
    with monkeypatch.context() as mp:
        mp.setattr("sprite_skills.indexer.index_skills", lambda _d, _c: {"indexed": 1})
        rx = await engine.recover_runtime("sqlite3 OperationalError: no such table skill_index")
        assert rx["recovered"] is True and "reindexed_skills_fts5" in rx["actions"]
    with monkeypatch.context() as mp:
        def _bad_idx(_d: Any, _c: Any) -> Any:
            raise RuntimeError("locked")

        mp.setattr("sprite_skills.indexer.index_skills", _bad_idx)
        rx_fail = await engine.recover_runtime("database is locked")
        assert "reindex_failed" in rx_fail["actions"]

    bad_gest = MagicMock()
    bad_gest.stop.side_effect = RuntimeError("cam stuck")
    engine.gestures = bad_gest
    cam_fail = await engine.recover_runtime("camera frame_read failed")
    assert "camera_release_failed" in cam_fail["actions"]

    # request_supervised_reload & consume_reload_request edge cases
    assert engine.consume_reload_request() is None
    engine.request_supervised_reload("patch applied", "a.py")
    assert engine.consume_reload_request()["reason"] == "patch applied"  # type: ignore[index]
    engine.reload_flag_path.write_text('"str_flag"', encoding="utf-8")
    assert engine.consume_reload_request() == {"reason": "reload"}
    engine.reload_flag_path.write_text("{corrupt", encoding="utf-8")
    assert engine.consume_reload_request() is None

    # extract_error_location skips .venv / 13_vendor_reference / outside project_root
    venv_file = tmp_path / ".venv" / "lib.py"
    venv_file.parent.mkdir(parents=True)
    venv_file.write_text("x = 1\n", encoding="utf-8")
    try:
        exec(compile("raise KeyError('v')\n", str(venv_file), "exec"), {})  # noqa: S102
    except KeyError as exc:
        assert extract_error_location(exc, tmp_path) == ("", 0)

    # search_healing_references: FTS5 hit, FTS5 error -> engines error -> skill_loader
    fts_ok = MagicMock()
    fts_ok.search.return_value = {"ok": True, "hits": [{"repo": "public-apis", "file": "README.md", "snippet": "api"}]}
    engine.repo_index = fts_ok
    refs_fts = engine.search_healing_references("ValueError", "bad response", "app.py")
    assert refs_fts["repos_checked"] == ["public-apis"]

    fts_bad = MagicMock()
    fts_bad.search.side_effect = RuntimeError("fts err")
    bad_eng = MagicMock()
    bad_eng.list_engines.side_effect = RuntimeError("eng err")
    bad_eng.search_repo_files.side_effect = RuntimeError("search err")
    sk_loader = MagicMock()
    sk_loader.search.return_value = [{"name": "retry-skill"}]
    engine.repo_index = fts_bad
    engine.engines = bad_eng
    engine.skill_loader = sk_loader
    refs_fb = engine.search_healing_references("ValueError", "bad response", "app.py")
    assert refs_fb["skills"] == ["retry-skill"]

    # diagnose_with_vision: missing key and exception
    engine.vision_diagnostics = True
    engine.vault = None
    assert (await engine.diagnose_with_vision())["skipped"] == "gemini_key_missing"

    fake_vault = MagicMock()
    fake_vault.get_secret.return_value = "fake-key-for-test"
    engine.vault = fake_vault

    async def _see_err(*a: Any, **kw: Any) -> Any:
        raise RuntimeError("vision boom")

    monkeypatch.setattr("sprite_core.self_heal.see_and_describe", _see_err)
    assert "vision boom" in (await engine.diagnose_with_vision())["error"]

    # diagnose_and_stage_fix: circuit breaker open, draft_failed, healed_verified + supervised reload
    target = tmp_path / "fixme.py"
    target.write_text("def val() -> int:\n    return 1\n", encoding="utf-8")
    sd = SelfDevAgent(tmp_path, tmp_path / "backups")
    heal = SelfHealEngine(tmp_path, tmp_path / "heal2", self_dev=sd, engines=_FakeEngines())
    heal.configure(auto_apply_code_patches=True, vision_diagnostics=False, max_attempts_per_hour=1)
    heal.cooldown_s = 0.0
    try:
        exec(compile("raise RuntimeError('fixme')\n", str(target), "exec"), {})  # noqa: S102
    except RuntimeError as exc:
        good_patch = '{"summary":"bump val","target":"return 1","replacement":"return 2"}'
        healed = await heal.diagnose_and_stage_fix(exc, adapter=_FakeAdapter(good_patch), use_vision=False)
        assert healed["status"] == "healed_verified" and healed["needs_restart"] is True
        assert heal.reload_flag_path.is_file()
        blocked = await heal.diagnose_and_stage_fix(exc, adapter=_FakeAdapter(good_patch), use_vision=False)
        assert blocked["status"] == "circuit_breaker_open"

    heal2 = SelfHealEngine(tmp_path, tmp_path / "heal3", self_dev=sd, engines=_FakeEngines())
    heal2.cooldown_s = 0.0
    try:
        exec(compile("raise RuntimeError('bad draft')\n", str(target), "exec"), {})  # noqa: S102
    except RuntimeError as exc:
        draft_fail = await heal2.diagnose_and_stage_fix(exc, adapter=_FakeAdapter("not json"), use_vision=False)
        assert draft_fail["status"] == "draft_failed"
