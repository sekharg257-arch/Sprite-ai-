"""Milestone 6 tests: PWA, owner-locked Telegram bot, voice pipeline, runbook, benchmark."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from common.telemetry import AuditStore
from common.vault import SecretBroker
from interfaces.telegram_bot import (
    MockTelegramTransport,
    OwnerLockedTelegramBot,
    TelegramUpdate,
)
from interfaces.voice_pipeline import (
    FullDuplexVoicePipeline,
    MockAsr,
    MockTts,
    MockVad,
    VoiceState,
)
from watchdog.supervisor import KillSwitchEpoch

ROOT = Path(__file__).resolve().parent.parent
PWA_DIR = ROOT / "src" / "interfaces" / "pwa"


def test_pwa_assets_csp_safe_dom_and_sw_api_bypass() -> None:
    required = ("index.html", "manifest.webmanifest", "sw.js", "styles.css", "app.js")
    for name in required:
        assert (PWA_DIR / name).is_file(), f"missing PWA asset: {name}"

    manifest = json.loads((PWA_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["name"] == "WinAI-OS Control Plane"
    assert manifest["display"] == "standalone"
    assert manifest["start_url"]

    index_html = (PWA_DIR / "index.html").read_text(encoding="utf-8")
    assert 'http-equiv="Content-Security-Policy"' in index_html
    assert "default-src 'self'" in index_html
    assert "script-src 'self'" in index_html
    assert "object-src 'none'" in index_html
    assert "/api/" not in index_html or "kill" in index_html.lower()

    app_js = (PWA_DIR / "app.js").read_text(encoding="utf-8")
    sw_js = (PWA_DIR / "sw.js").read_text(encoding="utf-8")
    forbidden = re.compile(
        r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|dangerouslySetInnerHTML|eval|Function)\b"
    )
    for label, text in (("index.html", index_html), ("app.js", app_js), ("sw.js", sw_js)):
        assert forbidden.search(text) is None, f"forbidden DOM/eval pattern in {label}"

    assert "navigator.credentials.get" in app_js
    assert "RTCPeerConnection" in app_js
    assert "/api/v1/kill" in app_js
    assert "/api/v1/audit" in app_js
    assert "createElement" in app_js
    assert "textContent" in app_js
    assert 'startsWith("/api/")' in sw_js
    assert 'startsWith("/ws/")' in sw_js
    assert "Authorization" in sw_js


def _make_bot(
    tmp_path: Path,
    secret_token: str,
    killed_reasons: list[str],
) -> tuple[OwnerLockedTelegramBot, AuditStore, MockTelegramTransport]:
    broker = SecretBroker()
    broker.store("TELEGRAM_BOT_TOKEN", secret_token)
    transport = MockTelegramTransport(voice_transcripts={"voice-1": "/status"})

    def _on_kill(reason: str) -> int:
        killed_reasons.append(reason)
        return 1

    audit = AuditStore(tmp_path / "tg_audit.db", scrubber=broker.scrubber)
    bot = OwnerLockedTelegramBot(
        owner_user_id=123456789,
        secret_broker=broker,
        audit_store=audit,
        transport=transport,
        status_callback=lambda: f"ok token={secret_token}",
        kill_callback=_on_kill,
        prompt_callback=lambda prompt: f"echo:{prompt}",
    )
    return bot, audit, transport


def test_telegram_owner_lock_rejects_spoofs_and_invalid_ids(tmp_path: Path) -> None:
    secret_token = "TG_TEST_SECRET_VALUE_9876543210"  # noqa: S105
    killed_reasons: list[str] = []
    bot, audit, transport = _make_bot(tmp_path, secret_token, killed_reasons)
    try:
        assert secret_token not in repr(bot) and secret_token not in repr(transport)
        broker = SecretBroker()
        for bad_owner_id in (0, -42, True, "123456789"):
            with pytest.raises(ValueError):
                OwnerLockedTelegramBot(
                    owner_user_id=bad_owner_id,  # type: ignore[arg-type]
                    secret_broker=broker,
                )
        spoof = TelegramUpdate(
            update_id=1, from_user_id=999999, chat_id=999999,
            username="owner_exact_handle", text="/kill spoofed",
        )
        assert bot.handle_update(spoof).reason == "owner_id_mismatch"
        edited = TelegramUpdate(
            update_id=2, from_user_id=123456789, chat_id=123456789, text="/kill", is_edited=True
        )
        forwarded = TelegramUpdate(
            update_id=3, from_user_id=123456789, chat_id=123456789, text="/kill", is_forwarded=True
        )
        group_chat = TelegramUpdate(
            update_id=4, from_user_id=123456789, chat_id=-10055, text="/status"
        )
        assert bot.handle_update(edited).reason == "edited_update_rejected"
        assert bot.handle_update(forwarded).reason == "forwarded_spoof_rejected"
        assert bot.handle_update(group_chat).reason == "non_private_chat_rejected"
        assert killed_reasons == []
        with pytest.raises(ValidationError):
            TelegramUpdate.model_validate(
                {"update_id": 5, "from_user_id": "123456789", "chat_id": 123456789, "text": "/help"}
            )
        ok, count, _ = audit.verify_integrity()
        assert ok is True and count == 4
    finally:
        audit.close()


def test_telegram_owner_commands_scrub_secrets_and_kill(tmp_path: Path) -> None:
    secret_token = "TG_TEST_SECRET_VALUE_9876543210"  # noqa: S105
    killed_reasons: list[str] = []
    bot, audit, _ = _make_bot(tmp_path, secret_token, killed_reasons)
    try:
        help_res = bot.handle_update(
            TelegramUpdate(update_id=6, from_user_id=123456789, chat_id=123456789, text="/help")
        )
        assert help_res.accepted is True and "/status" in help_res.reply_text
        status_res = bot.handle_update(
            TelegramUpdate(
                update_id=7, from_user_id=123456789, chat_id=123456789, voice_file_id="voice-1"
            )
        )
        assert status_res.accepted is True and status_res.command == "/status"
        assert secret_token not in status_res.reply_text
        prompt_res = bot.handle_update(
            TelegramUpdate(
                update_id=8, from_user_id=123456789, chat_id=123456789, text=f"check {secret_token}"
            )
        )
        assert prompt_res.accepted is True and secret_token not in prompt_res.reply_text
        kill_res = bot.handle_update(
            TelegramUpdate(
                update_id=9, from_user_id=123456789, chat_id=123456789, text="/kill panic_now"
            )
        )
        assert kill_res.accepted is True and kill_res.killed is True
        assert killed_reasons == ["panic_now"]
        ok, count, _ = audit.verify_integrity()
        assert ok is True and count == 4
        for rec in audit.list_records():
            assert secret_token not in json.dumps(rec.model_dump(mode="json"))
    finally:
        audit.close()


def test_voice_pipeline_barge_in_kill_epoch_and_redaction(tmp_path: Path) -> None:
    broker = SecretBroker()
    secret_phrase = "WINAI_VOICE_SECRET_445566"  # noqa: S105 - synthetic redaction canary
    broker.scrubber.register(secret_phrase)
    epoch = KillSwitchEpoch(state_file=tmp_path / "voice_kill.json")
    try:
        vad = MockVad()
        asr = MockAsr(transcripts=[f"open notes with {secret_phrase}"])
        tts = MockTts(chunk_size=6)
        pipeline = FullDuplexVoicePipeline(
            vad,
            asr,
            tts,
            scrubber=broker.scrubber,
            kill_epoch_provider=lambda: epoch.current_epoch,
            respond_callback=lambda text: f"Understood: {text}",
            end_silence_frames=2,
        )

        # Idle -> Listening -> Thinking -> Speaking (with scrubbed transcript/response)
        assert pipeline.process_frame(b"SIL").state is VoiceState.IDLE
        assert pipeline.process_frame(b"SPEECH:1").state is VoiceState.LISTENING
        assert pipeline.process_frame(b"SIL").state is VoiceState.LISTENING
        ev_speak = pipeline.process_frame(b"SIL")
        assert ev_speak.state is VoiceState.SPEAKING
        assert ev_speak.transcript is not None and secret_phrase not in ev_speak.transcript
        assert ev_speak.response_text is not None and secret_phrase not in ev_speak.response_text
        assert tts.is_speaking is True

        # Barge-in during SPEAKING cancels TTS immediately: SPEAKING -> INTERRUPTED -> LISTENING
        ev_barge = pipeline.process_frame(b"SPEECH:interrupt")
        assert ev_barge.interrupted is True
        assert ev_barge.state is VoiceState.LISTENING
        assert tts.is_speaking is False
        assert tts.cancelled_count == 1
        hist = pipeline.state_history
        assert VoiceState.INTERRUPTED in hist
        idx = hist.index(VoiceState.INTERRUPTED)
        assert hist[idx - 1] is VoiceState.SPEAKING
        assert hist[idx + 1] is VoiceState.LISTENING

        # Kill-epoch bump immediately halts pipeline and resets to IDLE
        epoch.bump("owner_voice_abort")
        ev_kill = pipeline.process_frame(b"SPEECH:after_kill")
        assert ev_kill.halted_by_kill is True
        assert ev_kill.state is VoiceState.IDLE
    finally:
        epoch.close()


def test_runbook_covers_required_sections() -> None:
    runbook = (ROOT / "docs" / "RUNBOOK.md").read_text(encoding="utf-8")
    for token in (
        "Tailscale",
        "tailscale serve",
        "Wake-on-LAN",
        "BitLocker",
        "TPM",
        "install_tasks.ps1",
        "DPAPI",
        "keyring",
        "Ctrl+Alt+Shift+K",
        "/api/v1/kill",
        "/api/v1/audit",
        "Skill Forge",
        "evals.benchmark_suite",
        "evals.redteam_injection",
    ):
        assert token in runbook, f"missing RUNBOOK section/token: {token}"


def test_benchmark_suite_passes_all_tiers_and_redteam() -> None:
    repo_root = str(ROOT)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from evals.benchmark_suite import run_benchmark_suite

    report = run_benchmark_suite()
    assert report["total_tasks"] >= 30
    assert report["passed"] == report["total_tasks"]
    assert report["pass_rate"] == 1.0
    assert report["redteam_bypass_rate"] == 0.0
    assert report["redteam_passed"] is True
    assert report["audit_chain_valid"] is True
    tier_dist = report["tier_distribution"]
    for tier in range(6):
        assert tier_dist.get(str(tier), 0) >= 1, f"tier {tier} missing from benchmark"
