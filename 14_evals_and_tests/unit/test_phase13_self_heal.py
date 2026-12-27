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
