from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sprite_core.models import ApprovalToken, RiskTier
from sprite_desktop.deskdive_client import DeskDiveClient, DeskDiveConfig
from sprite_desktop.pilot_adapter import DesktopPilotAdapter
from sprite_desktop.port import UNTRUSTED_SCREEN_TAG, DesktopAction, DesktopObservation


@pytest.mark.asyncio
async def test_deskdive_missing_binary_and_status() -> None:
    client = DeskDiveClient(DeskDiveConfig(binary_path="missing_deskdive_bin"))
    st = await client.session_status()
    assert st["installed"] is False
    assert st["halted"] is False
    obs = await client.desktop_observe()
    assert obs.source_trust == UNTRUSTED_SCREEN_TAG
    assert "deskdive_binary_missing" in obs.text_summary
    act = await client.desktop_act(DesktopAction(action_type="click", target={"x": 10, "y": 20}))
    assert act["ok"] is False
    ann = await client.overlay_annotate("Submit", 100, 200)
    assert ann["ok"] is False


@pytest.mark.asyncio
async def test_deskdive_kill_switch_within_budget_and_halt() -> None:
    client = DeskDiveClient(DeskDiveConfig(kill_abort_budget_ms=200))
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.wait.return_value = 0
    client._proc = fake_proc

    stop_res = await client.session_stop("double_esc")
    assert stop_res["stopped"] is True
    assert stop_res["within_budget"] is True
    fake_proc.terminate.assert_called_once()

    halted_act = await client.desktop_act(DesktopAction(action_type="click"))
    assert halted_act["ok"] is False
    assert halted_act["error"] == "session_halted_by_kill_switch"

    resumed = await client.session_resume()
    assert resumed["halted"] is False


@pytest.mark.asyncio
async def test_deskdive_rpc_timeout_and_kill_escalation() -> None:
    client = DeskDiveClient(DeskDiveConfig(binary_path="deskdive"))
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.wait.side_effect = subprocess.TimeoutExpired(cmd="deskdive", timeout=0.15)
    client._proc = fake_proc

    stop_res = await client.session_stop("stuck")
    assert stop_res["stopped"] is True
    fake_proc.kill.assert_called_once()


@pytest.mark.asyncio
async def test_deskdive_rpc_happy_path_mocked() -> None:
    client = DeskDiveClient(DeskDiveConfig(binary_path="deskdive"))
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None
    fake_proc.stdin = MagicMock()
    fake_proc.stdout = MagicMock()
    fake_proc.stdout.readline.return_value = '{"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n'

    with (
        patch.object(DeskDiveClient, "resolve_binary", return_value=Path("C:/bin/deskdive.exe")),
        patch("sprite_desktop.deskdive_client.subprocess.Popen", return_value=fake_proc) as popen_mock,
    ):
        res = await client.desktop_act(DesktopAction(action_type="type", text="hello"))
        assert res["ok"] is True
        assert popen_mock.call_args.kwargs.get("shell") is None
        fake_proc.stdin.write.assert_called_once()


@pytest.mark.asyncio
async def test_pilot_adapter_enforces_hitl_and_args_match() -> None:
    fake_desktop = MagicMock(spec=DeskDiveClient)

    async def _obs() -> DesktopObservation:
        return DesktopObservation(window_title="Browser", text_summary="btn")

    async def _act(_action: DesktopAction) -> dict[str, object]:
        return {"ok": True, "acted": True}

    fake_desktop.desktop_observe = _obs
    fake_desktop.desktop_act = _act

    pilot = DesktopPilotAdapter(fake_desktop)
    obs = await pilot.observe()
    assert obs.source_trust == UNTRUSTED_SCREEN_TAG

    action = DesktopAction(action_type="click", target={"x": 5, "y": 6})
    prop = pilot.propose_action(action, risk_tier=RiskTier.READ_ONLY, proposal_id="p-desk-1")
    assert prop.risk_tier == RiskTier.MUTATION
    assert prop.source_trust == UNTRUSTED_SCREEN_TAG

    blocked = await pilot.execute_action(action, prop, None)
    assert blocked["ok"] is False
    assert blocked["status"] == "blocked"

    token = ApprovalToken(
        proposal_id="p-desk-1",
        args_sha256=prop.args_sha256(),
        approver_channel="ui",
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    mismatch = await pilot.execute_action(DesktopAction(action_type="click", target={"x": 9, "y": 9}), prop, token)
    assert mismatch["reason"] == "action_args_mismatch"

    executed = await pilot.execute_action(action, prop, token)
    assert executed["ok"] is True
    assert executed["status"] == "executed"
