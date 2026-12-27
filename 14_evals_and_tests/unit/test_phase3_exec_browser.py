from __future__ import annotations

import hashlib
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Ensure quarantined skill_forge is importable directly without adding to core package-dir
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "08_sandbox_and_exec"))

from skill_forge.pipeline import SkillForgePipeline, static_audit_python

from sprite_browser.agent import BrowserExtraction, ObscuraBrowserAgent, validate_url
from sprite_browser.obscura_runner import ObscuraRunner, ObscuraRunnerConfig
from sprite_core.models import ApprovalToken
from sprite_exec.interpreter_worker import OpenInterpreterWorker


def test_obscura_runner_config_loopback_only() -> None:
    cfg = ObscuraRunnerConfig(cdp_host="127.0.0.1", cdp_port=9222)
    assert cfg.cdp_url == "http://127.0.0.1:9222"
    with pytest.raises(ValueError, match="127.0.0.1"):
        ObscuraRunnerConfig(cdp_host="0.0.0.0")  # noqa: S104
    with pytest.raises(ValueError, match="unprivileged"):
        ObscuraRunnerConfig(cdp_port=80)


def test_obscura_runner_missing_binary_and_stop() -> None:
    runner = ObscuraRunner(ObscuraRunnerConfig(binary_path="definitely_missing_obscura_bin"))
    st = runner.status()
    assert st["installed"] is False
    assert st["running"] is False
    res = runner.start()
    assert res["started"] is False
    assert res["reason"] == "obscura_binary_missing"
    assert runner.stop()["stopped"] is True


def test_obscura_runner_build_and_start_stop_mocked() -> None:
    runner = ObscuraRunner(ObscuraRunnerConfig(binary_path="obscura"))
    fake_proc = MagicMock()
    fake_proc.pid = 4321
    fake_proc.poll.return_value = None
    with (
        patch.object(ObscuraRunner, "resolve_binary", return_value=Path("C:/bin/obscura.exe")),
        patch("sprite_browser.obscura_runner.subprocess.Popen", return_value=fake_proc) as popen_mock,
    ):
        start_res = runner.start()
        assert start_res["started"] is True
        assert start_res["pid"] == 4321
        assert popen_mock.call_args.kwargs.get("shell") is None
        assert runner.start()["already_running"] is True
        stop_res = runner.stop()
        assert stop_res["stopped"] is True
        assert stop_res["was_running"] is True
        fake_proc.terminate.assert_called_once()


def test_browser_url_validation_and_untrusted_tag() -> None:
    assert validate_url("https://example.com/page") == "https://example.com/page"
    assert validate_url("https://sub.example.com/a", frozenset({"example.com"}))
    with pytest.raises(ValueError, match="Unsupported"):
        validate_url("file:///C:/Windows/System32/config")
    with pytest.raises(ValueError, match="allowlist"):
        validate_url("https://evil.org/x", frozenset({"example.com"}))
    fake_secret = "sk-" + secrets.token_hex(16)
    ext = BrowserExtraction(url="https://example.com", title="hi", text=f"key={fake_secret}")
    payload = ext.to_payload()
    assert payload["source_trust"] == "untrusted_web"
    assert fake_secret not in payload["text"]
    assert "[REDACTED]" in payload["text"]


@pytest.mark.asyncio
async def test_browser_agent_health_and_fetch_mocked() -> None:
    agent = ObscuraBrowserAgent()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = "hello web"
    mock_resp.raise_for_status = MagicMock()

    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    mock_client.get.return_value = mock_resp

    with patch("sprite_browser.agent.httpx.AsyncClient", return_value=mock_client):
        health = await agent.health()
        assert health["cdp_reachable"] is True
        ext = await agent.fetch_text("https://example.com")
        assert ext.source_trust == "untrusted_web"
        assert ext.text == "hello web"


def test_open_interpreter_worker_argv_and_modes() -> None:
    worker = OpenInterpreterWorker()
    argv = worker.build_argv("list files", sandbox_mode="read-only")
    assert argv[:4] == ["wsl", "-d", "Ubuntu", "--"]
    assert "--json" in argv
    assert "--ask-for-approval" in argv
    assert "on-request" in argv
    with pytest.raises(ValueError, match="Disallowed sandbox mode"):
        worker.build_argv("hi", sandbox_mode="danger-full-access")
    with pytest.raises(ValueError, match="Unsupported sandbox mode"):
        OpenInterpreterWorker(default_sandbox="unrestricted")
    assert worker.health()["raw_host_shell"] is False


@pytest.mark.asyncio
async def test_open_interpreter_worker_execution_mocked() -> None:
    worker = OpenInterpreterWorker()
    with patch("sprite_exec.interpreter_worker.shutil.which", return_value=None):
        res = await worker.run_task("status")
        assert res.ok is False
        assert res.returncode == 127

    fake_proc = MagicMock(returncode=0, stdout='{"event":"done"}\nplain\n', stderr="")
    with (
        patch("sprite_exec.interpreter_worker.shutil.which", return_value="C:/Windows/System32/wsl.exe"),
        patch.object(OpenInterpreterWorker, "_run_blocking", return_value=fake_proc),
    ):
        res = await worker.run_task("status")
        assert res.ok is True
        assert res.parsed_events == ({"event": "done"},)


def test_skill_forge_quarantine_pipeline(tmp_path: Path) -> None:
    forge = SkillForgePipeline(tmp_path / "staging", tmp_path / "custom_signed")
    md = "---\nname: safe-math\ndescription: simple arithmetic\n---\n# Safe Math\n"
    staged = forge.stage_skill("safe-math", md, helper_py="def add(a: int, b: int) -> int:\n    return a + b\n")
    assert (staged / "SKILL.md").is_file()
    assert forge.static_audit("safe-math").ok is True
    assert forge.sandbox_compile_check("safe-math")["ok"] is True

    proposal = forge.build_promotion_proposal("p-forge-1", "safe-math")
    blocked = forge.promote_signed("safe-math", proposal, None)
    assert blocked["ok"] is False

    token = ApprovalToken(
        proposal_id="p-forge-1",
        args_sha256=proposal.args_sha256(),
        approver_channel="ui",
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    promoted = forge.promote_signed("safe-math", proposal, token)
    assert promoted["ok"] is True
    assert promoted["hot_loaded"] is False
    assert (tmp_path / "custom_signed" / "safe-math" / "SKILL.md").is_file()
    assert not (tmp_path / "custom_signed" / "safe-math" / "helper.py").exists()
    expected_sha = hashlib.sha256(md.encode("utf-8")).hexdigest()
    assert promoted["sha256"] == expected_sha


def test_skill_forge_static_audit_blocks_unsafe_code() -> None:
    bad_code = "import subprocess\nfrom os import system\nx = eval('1+1')\ny = ().__class__.__mro__\n"
    report = static_audit_python(bad_code)
    assert report.ok is False
    assert "forbidden_import: subprocess" in report.violations
    assert "forbidden_import: os" in report.violations
    assert "forbidden_call: eval" in report.violations
    assert "forbidden_dunder_access: __class__" in report.violations
