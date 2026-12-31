"""Milestone 1 tests for common schemas/config/vault/telemetry, IPC, and watchdog."""

from __future__ import annotations

import logging
import sqlite3
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from common.config import ConfigValidationError, load_configs
from common.schemas import (
    CapabilityLease,
    HeartbeatPayload,
    IpcEnvelope,
    KillState,
    SideEffectClass,
    TaintedValue,
    TaintLevel,
    ToolContract,
    join_taint,
)
from common.telemetry import AuditStore, RedactingFormatter, create_redacted_logger
from common.vault import (
    DpapiSecretBackend,
    InMemorySecretBackend,
    KeyringSecretBackend,
    SecretBroker,
    SecretScrubber,
    SecretVaultError,
)
from ipc.framing import (
    HEADER_STRUCT,
    MAX_FRAME_BYTES,
    EpochMismatchError,
    FrameAuthError,
    FrameSizeError,
    IpcFrameError,
    NonceCache,
    ReplayError,
    decode_frame,
    encode_frame,
    extract_frame_length,
)
from ipc.named_pipe import (
    FILE_FLAG_FIRST_PIPE_INSTANCE,
    PIPE_REJECT_REMOTE_CLIENTS,
    InMemoryDuplexChannel,
    IpcChannelError,
    NamedPipeSecurityConfig,
    PeerIdentity,
    WindowsNamedPipeChannel,
)
from watchdog.supervisor import (
    HeartbeatMonitor,
    HeartbeatStatus,
    KillHotkeySpec,
    KillSwitchEpoch,
    KillSwitchError,
    MockJobObjectGuard,
    WindowsJobObjectGuard,
    register_kill_hotkey_listener,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _fake_token(prefix: str, body_char: str, length: int = 24) -> str:
    return prefix + (body_char * length)


def _sample_envelope(
    *,
    nonce: str = "nonce-00000001",
    kill_epoch: int = 1,
    seq: int = 1,
    timestamp_ms: int | None = None,
    payload: dict[str, object] | None = None,
) -> IpcEnvelope:
    return IpcEnvelope(
        msg_id="msg-1",
        msg_type="ping",
        sender="winai-worker",
        kill_epoch=kill_epoch,
        seq=seq,
        nonce=nonce,
        timestamp_ms=int(time.time() * 1000) if timestamp_ms is None else timestamp_ms,
        payload=payload or {"ok": True},
    )


def test_schemas_and_taint_join() -> None:
    assert (
        TaintLevel.TRUSTED_OWNER
        < TaintLevel.INTERNAL_MEMORY
        < TaintLevel.UNTRUSTED_FILE
        < TaintLevel.UNTRUSTED_WEB
        < TaintLevel.UNTRUSTED_COMMS
    )
    assert join_taint(TaintLevel.INTERNAL_MEMORY, TaintLevel.UNTRUSTED_WEB) == (
        TaintLevel.UNTRUSTED_WEB
    )
    tainted = TaintedValue(value="hello", taint=TaintLevel.INTERNAL_MEMORY, source="mem")
    joined = tainted.join(TaintLevel.UNTRUSTED_FILE, source="file.txt")
    assert joined.taint == TaintLevel.UNTRUSTED_FILE
    assert joined.provenance == ("file.txt",)
    with pytest.raises(ValidationError):
        joined.value = "mutated"

    contract = ToolContract(
        name="fs.read",
        side_effect_class=SideEffectClass.READ,
        pre_condition="path in workspace",
        post_condition="content returned",
        rollback_hint="read-only no rollback",
    )
    assert contract.requires_lease is True
    with pytest.raises(ValidationError):
        ToolContract(
            name="bad",
            side_effect_class=SideEffectClass.READ,
            pre_condition="   ",
            post_condition="x",
            rollback_hint="y",
        )

    now = datetime.now(UTC)
    lease = CapabilityLease(
        jti="jti-12345678",
        tool_name="fs.read",
        side_effect_class=SideEffectClass.READ,
        args_sha256="a" * 64,
        run_id="run-1",
        kill_epoch=0,
        taint_ceiling=TaintLevel.TRUSTED_OWNER,
        issued_at=now,
        expires_at=now + timedelta(seconds=30),
    )
    assert lease.max_calls == 1
    with pytest.raises(ValidationError):
        CapabilityLease(
            jti="jti-12345678",
            tool_name="fs.read",
            side_effect_class=SideEffectClass.READ,
            args_sha256="not-hex",
            run_id="run-1",
            kill_epoch=0,
            taint_ceiling=TaintLevel.TRUSTED_OWNER,
            issued_at=now,
            expires_at=now + timedelta(seconds=30),
        )
    with pytest.raises(ValidationError):
        CapabilityLease(
            jti="jti-12345678",
            tool_name="fs.read",
            side_effect_class=SideEffectClass.READ,
            args_sha256="b" * 64,
            run_id="run-1",
            kill_epoch=0,
            taint_ceiling=TaintLevel.TRUSTED_OWNER,
            issued_at=now,
            expires_at=now,
        )


def test_load_configs_valid_and_fail_closed(tmp_path: Path) -> None:
    configs = load_configs(REPO_ROOT / "config")
    assert configs.policy.fail_closed is True
    assert configs.privacy.log_matched_content is False
    assert configs.models.routing.off_laptop_default is False

    with pytest.raises(ConfigValidationError, match="missing required config file"):
        load_configs(tmp_path)

    bad_dir = tmp_path / "bad_cfg"
    bad_dir.mkdir()
    for name in ("policy.yaml", "privacy_exclusions.yaml", "models.yaml"):
        (bad_dir / name).write_text("not: [valid: yaml", encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="failed to parse"):
        load_configs(bad_dir)

    non_dict_dir = tmp_path / "list_cfg"
    non_dict_dir.mkdir()
    (non_dict_dir / "policy.yaml").write_text("- item\n", encoding="utf-8")
    (non_dict_dir / "privacy_exclusions.yaml").write_text("{}\n", encoding="utf-8")
    (non_dict_dir / "models.yaml").write_text("{}\n", encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="must be a mapping"):
        load_configs(non_dict_dir)

    unsafe_dir = tmp_path / "unsafe_cfg"
    unsafe_dir.mkdir()
    policy_text = (REPO_ROOT / "config" / "policy.yaml").read_text(encoding="utf-8")
    (unsafe_dir / "policy.yaml").write_text(
        policy_text.replace("fail_closed: true", "fail_closed: false", 1),
        encoding="utf-8",
    )
    for name in ("privacy_exclusions.yaml", "models.yaml"):
        (unsafe_dir / name).write_text(
            (REPO_ROOT / "config" / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    with pytest.raises(ConfigValidationError, match="invalid schema"):
        load_configs(unsafe_dir)


def test_secret_broker_scrubber_and_env() -> None:
    backend = InMemorySecretBackend()
    broker = SecretBroker(backend=backend)
    sample_val = "custom-vault-value-987654321"
    broker.store("MY_API_KEY", sample_val)
    assert broker.has("MY_API_KEY") is True
    assert broker.list_names() == ("MY_API_KEY",)
    assert sample_val not in repr(broker)
    assert sample_val not in repr(backend)
    assert sample_val not in repr(broker.scrubber)

    env = broker.build_subprocess_env(["MY_API_KEY"], base_env={"PATH": "C:\\Windows"})
    assert env == {"PATH": "C:\\Windows", "MY_API_KEY": sample_val}
    with pytest.raises(SecretVaultError, match="missing"):
        broker.build_subprocess_env(["MISSING_KEY"])
    with pytest.raises(SecretVaultError, match="invalid secret name"):
        broker.store("../bad", "value")
    with pytest.raises(SecretVaultError, match="empty"):
        broker.store("EMPTY_KEY", "")

    assert broker.scrub(f"leak={sample_val}") == "leak=[REDACTED]"
    assert broker.delete("MY_API_KEY") is True
    assert broker.delete("MY_API_KEY") is False
    assert broker.has("MY_API_KEY") is False

    scrubber = SecretScrubber()
    samples = [
        _fake_token("sk-" + "proj-", "a"),
        _fake_token("nv" + "api-", "b"),
        _fake_token("gh" + "p_", "c"),
        _fake_token("AI" + "za", "d", 32),
        _fake_token("cf" + "at_", "e"),
        _fake_token("cf" + "ut_", "f"),
        _fake_token("Bea" + "rer ", "g", 28),
    ]
    for sample in samples:
        assert "[REDACTED]" in scrubber.scrub(f"header {sample} tail")
        assert sample not in scrubber.scrub(f"header {sample} tail")

    scrubbed_obj = scrubber.scrub_obj({"nested": [samples[0], ("ok", samples[1])]})
    assert scrubbed_obj == {"nested": ["[REDACTED]", ("ok", "[REDACTED]")]}

    logger = create_redacted_logger("winai.test.redacted", scrubber)
    formatter = RedactingFormatter(scrubber)
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, f"tok={samples[2]}", (), None)
    assert samples[2] not in formatter.format(rec)
    assert logger.level == logging.INFO

    if sys.platform == "win32":
        with pytest.raises(SecretVaultError, match="keyring"):
            KeyringSecretBackend()


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI requires Windows")
def test_dpapi_secret_backend_round_trip(tmp_path: Path) -> None:
    backend = DpapiSecretBackend(tmp_path / "vault")
    broker = SecretBroker(backend=backend)
    dpapi_val = "dpapi-roundtrip-value-123456"
    broker.store("DPAPI_TEST_KEY", dpapi_val)
    raw_blob = (tmp_path / "vault" / "DPAPI_TEST_KEY.dpapi").read_bytes()
    assert dpapi_val.encode("utf-8") not in raw_blob
    assert dpapi_val not in repr(backend)
    assert broker.build_subprocess_env(["DPAPI_TEST_KEY"])["DPAPI_TEST_KEY"] == dpapi_val
    assert broker.list_names() == ("DPAPI_TEST_KEY",)
    assert broker.delete("DPAPI_TEST_KEY") is True
    assert broker.has("DPAPI_TEST_KEY") is False


def test_audit_store_hash_chain_and_tamper_detection(tmp_path: Path) -> None:
    db_path = tmp_path / "audit.db"
    scrubber = SecretScrubber()
    fake_api = _fake_token("sk-", "z")
    with AuditStore(db_path, scrubber=scrubber) as store:
        r1 = store.append(
            actor="daemon",
            action="startup",
            decision="allow",
            kill_epoch=0,
            details={"note": f"key={fake_api}"},
        )
        r2 = store.append(
            actor="worker",
            action="write",
            decision="allow",
            kill_epoch=0,
            side_effect_class=SideEffectClass.LOCAL_WRITE,
            details={"path": "a.txt"},
        )
        assert r2.prev_hash == r1.entry_hash
        assert fake_api not in r1.details["note"]
        assert store.verify_integrity() == (True, 2, None)
        assert len(store.list_records()) == 2

    conn = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE audit_log SET action = 'evil' WHERE seq = 1")
        conn.execute("DROP TRIGGER audit_log_no_update")
        conn.execute("UPDATE audit_log SET action = 'evil' WHERE seq = 1")
        conn.commit()
    finally:
        conn.close()

    with AuditStore(db_path) as store:
        ok, bad_seq, reason = store.verify_integrity()
        assert ok is False
        assert bad_seq == 1
        assert reason == "entry_hash mismatch"


def test_ipc_framing_auth_replay_and_bounds() -> None:
    key = b"k" * 32
    env = _sample_envelope(nonce="nonce-unique-0001")
    frame = encode_frame(env, key)
    length = extract_frame_length(frame[: HEADER_STRUCT.size])
    assert length == len(frame) - HEADER_STRUCT.size

    cache = NonceCache(max_size=2, max_age_ms=5_000)
    decoded = decode_frame(frame, key, nonce_cache=cache, expected_kill_epoch=1)
    assert decoded == env

    with pytest.raises(ReplayError, match="replayed"):
        decode_frame(frame, key, nonce_cache=cache, expected_kill_epoch=1)

    with pytest.raises(FrameAuthError, match="HMAC"):
        decode_frame(frame, b"x" * 32)

    with pytest.raises(EpochMismatchError):
        decode_frame(frame, key, expected_kill_epoch=99)

    with pytest.raises(FrameSizeError):
        encode_frame(_sample_envelope(payload={"blob": "a" * 2048}), key, max_frame_bytes=128)
    with pytest.raises(FrameSizeError):
        extract_frame_length(HEADER_STRUCT.pack(MAX_FRAME_BYTES + 1))
    with pytest.raises(FrameSizeError):
        decode_frame(b"\x00\x01", key)

    stale_ts = int(time.time() * 1000) - 60_000
    with pytest.raises(ReplayError, match="stale"):
        cache.check_and_record("stale-nonce", stale_ts)
    with pytest.raises(ReplayError, match="future"):
        cache.check_and_record("future-nonce", int(time.time() * 1000) + 120_000)
    with pytest.raises(IpcFrameError, match="unsupported"):
        encode_frame(env, key, codec="bogus")
    with pytest.raises(IpcFrameError, match="msgpack"):
        encode_frame(env, key, codec="msgpack")
    with pytest.raises(FrameSizeError):
        decode_frame(HEADER_STRUCT.pack(4) + b"ab", key)
    with pytest.raises(IpcFrameError, match="missing envelope"):
        decode_frame(HEADER_STRUCT.pack(2) + b"{}", key)
    bad_mac_body = b'{"envelope":{},"mac":1}'
    with pytest.raises(FrameAuthError, match="mac must be a string"):
        decode_frame(HEADER_STRUCT.pack(len(bad_mac_body)) + bad_mac_body, key)
    with pytest.raises(ReplayError, match="empty"):
        cache.check_and_record("   ", int(time.time() * 1000))
    with pytest.raises(ValueError, match="max_size"):
        NonceCache(max_size=0)
    with pytest.raises(ValueError, match="max_age_ms"):
        NonceCache(max_age_ms=0)


@pytest.mark.asyncio
async def test_named_pipe_security_and_duplex_channel() -> None:
    cfg = NamedPipeSecurityConfig(
        pipe_name=r"\\.\pipe\winai-os-v1-test",
        owner_sid="S-1-5-21-100-200-300-1001",
        service_sid="S-1-5-80-12345-67890",
    )
    sddl = cfg.build_sddl()
    assert sddl.startswith("D:P")
    assert "S-1-5-21-100-200-300-1001" in sddl
    assert "S-1-5-80-12345-67890" in sddl
    assert "WD" not in sddl
    assert cfg.pipe_mode() & PIPE_REJECT_REMOTE_CLIENTS
    assert cfg.pipe_open_mode() & FILE_FLAG_FIRST_PIPE_INSTANCE

    with pytest.raises(ValidationError):
        NamedPipeSecurityConfig(
            pipe_name=r"\\.\pipe\wrong",
            owner_sid="S-1-5-21-1-2-3-4",
        )
    with pytest.raises(ValidationError):
        NamedPipeSecurityConfig(
            pipe_name=r"\\.\pipe\winai-os-v1-test",
            owner_sid="S-1-5-21-1-2-3-4",
            reject_remote_clients=False,
        )
    with pytest.raises(ValidationError):
        NamedPipeSecurityConfig(pipe_name=r"\\.\pipe\winai-os-v1-test", owner_sid="bad-sid")
    with pytest.raises(ValidationError):
        NamedPipeSecurityConfig(
            pipe_name=r"\\.\pipe\winai-os-v1-test",
            owner_sid="S-1-5-21-1-2-3-4",
            service_sid="WD",
        )
    sy_cfg = NamedPipeSecurityConfig(
        pipe_name=r"\\.\pipe\winai-os-v1-sy",
        owner_sid="S-1-5-21-1-2-3-4",
    )
    assert sy_cfg.build_sddl() == "D:P(A;;GA;;;SY)(A;;GA;;;S-1-5-21-1-2-3-4)"

    assert PeerIdentity(pid=1234).pid == 1234
    with pytest.raises(ValueError, match="role"):
        WindowsNamedPipeChannel(security=cfg, mac_key=b"m" * 32, role="invalid")
    win_chan = WindowsNamedPipeChannel(security=cfg, mac_key=b"m" * 32, role="client")
    with pytest.raises(IpcChannelError):
        win_chan.open_client()
    with pytest.raises(IpcChannelError):
        await win_chan.send(_sample_envelope(nonce="win-closed-0001"))
    with pytest.raises(IpcChannelError):
        await win_chan.receive(timeout=0.1)
    await win_chan.close()

    class _RejectVerifier:
        def verify(self, peer: PeerIdentity) -> bool:
            return False

    reject_chan = WindowsNamedPipeChannel(
        security=cfg,
        mac_key=b"m" * 32,
        role="client",
        peer_verifier=_RejectVerifier(),
    )
    reject_chan._handle = 1234
    with pytest.raises(IpcChannelError, match="GetNamedPipeClientProcessId"):
        reject_chan._verify_client_peer()
    reject_chan._handle = None

    epoch = {"val": 1}
    a, b = InMemoryDuplexChannel.create_pair(b"s" * 32, expected_kill_epoch_fn=lambda: epoch["val"])
    async with a, b:
        env = _sample_envelope(nonce="duplex-nonce-0001", kill_epoch=1)
        await a.send(env)
        got = await b.receive(timeout=1.0)
        assert got == env
        await a.inject_raw_frame(HEADER_STRUCT.pack(4) + b"bad!")
        with pytest.raises(IpcFrameError):
            await b.receive(timeout=1.0)
        epoch["val"] = 2
        await a.send(_sample_envelope(nonce="duplex-nonce-0002", kill_epoch=1))
        with pytest.raises(EpochMismatchError):
            await b.receive(timeout=1.0)
    with pytest.raises(IpcChannelError, match="closed"):
        await a.send(_sample_envelope(nonce="duplex-closed-01", kill_epoch=1))
    with pytest.raises(IpcChannelError, match="closed"):
        await a.inject_raw_frame(b"0000")
    with pytest.raises(IpcChannelError, match="closed"):
        await a.receive(timeout=0.1)
    c, d = InMemoryDuplexChannel.create_pair(b"q" * 32)
    await c.close()
    with pytest.raises(IpcChannelError, match="peer closed"):
        await d.receive(timeout=0.5)
    await d.close()


def test_watchdog_kill_epoch_heartbeat_job_and_hotkey(tmp_path: Path) -> None:
    state_file = tmp_path / "kill.json"
    db_path = tmp_path / "kill.db"
    observed: list[KillState] = []
    store = KillSwitchEpoch(state_file=state_file, db_path=db_path)
    store.add_listener(observed.append)
    assert store.current_epoch == 0
    tripped = store.bump("emergency", triggered_by="owner")
    assert tripped.kill_epoch == 1
    assert tripped.killed is True
    assert len(observed) == 1
    store.close()

    reloaded = KillSwitchEpoch(state_file=state_file, db_path=db_path)
    assert reloaded.current_epoch == 1
    assert reloaded.state().killed is True
    with pytest.raises(KillSwitchError, match="reason"):
        reloaded.resume("   ")
    resumed = reloaded.resume("owner verified safe", triggered_by="owner")
    assert resumed.kill_epoch == 1
    assert resumed.killed is False
    reloaded.close()

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    with pytest.raises(KillSwitchError, match="corrupted"):
        KillSwitchEpoch(state_file=corrupt)

    monitor = HeartbeatMonitor(
        deadman_timeout_seconds=2.0,
        base_backoff_seconds=0.5,
        max_backoff_seconds=2.0,
    )
    assert monitor.status("worker") == HeartbeatStatus.UNKNOWN
    hb = HeartbeatPayload(component="worker", pid=42, kill_epoch=1, timestamp_ms=1000)
    monitor.record(hb, now_monotonic=10.0)
    assert monitor.status("worker", now_monotonic=11.0) == HeartbeatStatus.HEALTHY
    assert monitor.status("worker", now_monotonic=13.0) == HeartbeatStatus.STALE
    assert monitor.stale_components(now_monotonic=13.0) == ["worker"]
    assert monitor.get_last_heartbeat("worker") == hb
    assert monitor.next_restart_delay("worker") == 0.5
    assert monitor.next_restart_delay("worker") == 1.0
    assert monitor.next_restart_delay("worker") == 2.0
    assert monitor.next_restart_delay("worker") == 2.0
    monitor.record(hb, now_monotonic=20.0)
    assert monitor.next_restart_delay("worker") == 0.5

    mock_job = MockJobObjectGuard()
    mock_job.assign_pid(101)
    mock_job.terminate()
    assert mock_job.terminated is True and mock_job.closed is True
    with pytest.raises(KillSwitchError):
        mock_job.assign_pid(102)

    if sys.platform == "win32":
        real_job = WindowsJobObjectGuard()
        assert real_job.closed is False
        real_job.close()
        assert real_job.closed is True

    spec = KillHotkeySpec()
    assert spec.combo == "Ctrl+Alt+Shift+K"
    fired: list[bool] = []
    unreg_noop = register_kill_hotkey_listener(spec, lambda: fired.append(True))
    unreg_noop()
    assert fired == []
    unreg = register_kill_hotkey_listener(
        spec,
        lambda: fired.append(True),
        backend=lambda _spec, cb: (cb(), lambda: None)[1],
    )
    unreg()
    assert fired == [True]
