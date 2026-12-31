from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from sprite_core.models import RiskTier, ToolProposal
from sprite_core.policy import effective_risk_tier, redact_secrets
from sprite_core.system_tools import is_catastrophic_command, run_approved_terminal
from sprite_core.whatsapp_desktop import _chat_matches_contact, send_whatsapp_desktop


@pytest.mark.parametrize(
    "arg_value",
    [
        "del /f /q foo.txt",
        "del /s foo",
        "erase old.log",
        "rd /s /q build",
        "rmdir temp",
        "Remove-Item -Path ./tmp -Recurse",
        "Clear-Content secret.txt",
        "Format-Volume -DriveLetter D",
        "format c:",
        "diskpart",
        r"reg delete HKCU\Software\Demo",
        r"cipher /w:C:\temp",
        "bcdedit /deletevalue safeboot",
        "git clean -fd",
        "git reset --hard HEAD~1",
        "DROP TABLE users;",
        "TRUNCATE TABLE audit_log;",
        "wipe disk now",
        "shred -u key.pem",
        "rm -rf ./cache",
    ],
)
def test_effective_risk_tier_scans_args_recursively(arg_value: str) -> None:
    proposal = ToolProposal(
        proposal_id="p-safe",
        tool_name="run_note",
        server_id="local",
        args={"nested": [{"cmd": arg_value}]},
        risk_tier=RiskTier.READ_ONLY,
        summary="benign wrapper",
    )
    assert effective_risk_tier(proposal) == RiskTier.DESTRUCTIVE


def test_effective_risk_tier_handles_non_jsonable_args_and_cf_redaction() -> None:
    class _Weird:
        def __str__(self) -> str:
            raise RuntimeError("boom")

    proposal = ToolProposal(
        proposal_id="p-weird",
        tool_name="read_status",
        server_id="local",
        args={"obj": _Weird(), "tuple": ("ok", b"git reset --hard")},
        risk_tier=RiskTier.READ_ONLY,
        summary="inspect",
    )
    assert effective_risk_tier(proposal) == RiskTier.DESTRUCTIVE

    benign = ToolProposal(
        proposal_id="p-ok",
        tool_name="read_status",
        server_id="local",
        args={"obj": _Weird(), "count": 3, "flag": True, "empty": None},
        risk_tier=RiskTier.READ_ONLY,
        summary="status",
    )
    assert effective_risk_tier(benign) == RiskTier.READ_ONLY

    cf_tok = "cfut_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    sha40 = "a" * 40
    assert redact_secrets(f"token={cf_tok}") == "token=[REDACTED]"
    assert redact_secrets(f"commit={sha40}") == f"commit={sha40}"


@pytest.mark.parametrize(
    "command",
    [
        "format c:",
        "format D: /fs:ntfs",
        "Format-Volume -DriveLetter C",
        "diskpart",
        r"cipher /w:C:\ ",
        "bcdedit /set testsigning on",
        r"rd /s /q c:\ ",
        r"rd /s/q C:\Windows",
        r"rmdir /s /q C:\Users",
        r"del /f /s /q c:\ ",
        r"Remove-Item -Recurse C:\Windows",
        r"Remove-Item C:\Windows\System32 -Recurse -Force",
        "rm -rf /",
        "rm -rf /*",
        "rm -r -f --no-preserve-root /",
    ],
)
def test_catastrophic_commands_hard_blocked(command: str) -> None:
    blocked, reason = is_catastrophic_command(command)
    assert blocked is True and reason
    res = run_approved_terminal(command)
    assert res["ok"] is False
    assert res["error"] == f"blocked_catastrophic_target:{reason}"


@pytest.mark.parametrize(
    "command",
    [
        "echo hello",
        "python --version",
        "rm -rf /tmp/sprite-scratch",
        r"rd /s /q C:\SpriteProjects\demo",
        "",
    ],
)
def test_non_catastrophic_commands_not_hard_blocked(command: str) -> None:
    blocked, reason = is_catastrophic_command(command)
    assert blocked is False and reason == ""


def test_whatsapp_contact_title_verification() -> None:
    assert _chat_matches_contact("Mom (Online)", "Mom") is True
    assert _chat_matches_contact("Manju Kumar", "Manju") is True
    assert _chat_matches_contact("+91 98765 43210", "9876543210") is True
    assert _chat_matches_contact("Boss", "Mom") is False
    assert _chat_matches_contact("John Doe", "John Smith") is False
    assert _chat_matches_contact("", "Mom") is True

    assert send_whatsapp_desktop("Mom", "Hi", dry_run=True)["dry_run"] is True

    wa_win = MagicMock(title="WhatsApp", isMinimized=False, left=0, top=0, width=900, height=700)
    fake_pyauto = MagicMock()
    fake_clip = MagicMock()
    fake_clip.paste.return_value = "prev"

    header_ctrl = MagicMock()
    header_ctrl.is_visible.return_value = True
    header_ctrl.window_text.return_value = "Boss"
    header_ctrl.element_info.name = "Boss"
    fake_uia_win = MagicMock()
    fake_uia_win.exists.return_value = True
    fake_uia_win.descendants.return_value = [header_ctrl]
    fake_desktop = MagicMock()
    fake_desktop.return_value.window.return_value = fake_uia_win

    with (
        patch("sprite_core.whatsapp_desktop._ui_auto_available", return_value=True),
        patch("sprite_core.whatsapp_desktop._focus_whatsapp_window", return_value=wa_win),
        patch("sprite_core.whatsapp_desktop._focus_whatsapp_compose_box", return_value="uia_message_edit"),
        patch("sprite_core.whatsapp_desktop.os.startfile", create=True),
        patch("sprite_core.whatsapp_desktop.time.sleep"),
        patch.dict(
            sys.modules,
            {
                "pyautogui": fake_pyauto,
                "pyperclip": fake_clip,
                "pywinauto": types.SimpleNamespace(Desktop=fake_desktop),
            },
        ),
    ):
        mismatch = send_whatsapp_desktop("Mom", "Secret note", press_enter=True)
        assert mismatch == {
            "ok": False,
            "error": "target_chat_mismatch",
            "expected": "Mom",
            "actual": "Boss",
        }
        fake_pyauto.reset_mock()
        header_ctrl.window_text.return_value = "Mom"
        header_ctrl.element_info.name = "Mom"
        matched = send_whatsapp_desktop("Mom", "Hello!", press_enter=True)
        assert matched["ok"] is True and matched["sent"] is True

        header_ctrl.window_text.return_value = "Boss"
        bypassed = send_whatsapp_desktop("Mom", "Hello!", verify_contact_title=False, press_enter=False)
        assert bypassed["ok"] is True
