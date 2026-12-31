"""Milestone 1 tests for FastAPI control plane daemon and interactive worker skeleton."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from common.schemas import HeartbeatPayload, IpcEnvelope, KillState
from daemon.app import DaemonSettings, create_app
from ipc.framing import HEADER_STRUCT
from ipc.named_pipe import InMemoryDuplexChannel
from watchdog.supervisor import MockJobObjectGuard
from worker.runtime import WorkerConfig, WorkerHaltedError, WorkerRuntime


def _make_settings(tmp_path: Path, **kwargs: object) -> DaemonSettings:
    return DaemonSettings(
        db_path=tmp_path / "daemon.db",
        kill_state_path=tmp_path / "kill_state.json",
        **kwargs,  # type: ignore[arg-type]
    )


def test_daemon_local_only_and_auth_guards(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/v1/health").status_code == 200
        bad_host = client.get("/api/v1/health", headers={"Host": "evil.example:8765"})
        assert bad_host.status_code == 403
        bad_origin = client.get(
            "/api/v1/health",
            headers={"Origin": "https://attacker.example"},
        )
        assert bad_origin.status_code == 403

        assert client.get("/api/v1/audit").status_code == 401
        assert (
            client.post("/api/v1/kill", headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )
        assert client.post("/api/v1/heartbeat", json={}).status_code == 401

        sess = client.post("/api/v1/session")
        assert sess.status_code == 200
        tok = sess.json()["session_token"]
        audit_ok = client.get("/api/v1/audit", headers={"Authorization": f"Bearer {tok}"})
        assert audit_ok.status_code == 200

    with TestClient(app, base_url="http://127.0.0.1:8765", client=("192.0.2.5", 50000)) as remote:
        assert remote.post("/api/v1/session").status_code == 403

    wildcard_host = ".".join(("0", "0", "0", "0"))
    with pytest.raises(ValueError, match="loopback"):
        _make_settings(tmp_path, host=wildcard_host)


def test_daemon_kill_resume_audit_and_ws_broadcast(tmp_path: Path) -> None:
    hook_events: list[KillState] = []
    app = create_app(_make_settings(tmp_path), revocation_hook=hook_events.append)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        tok = client.post("/api/v1/session").json()["session_token"]
        auth = {"Authorization": f"Bearer {tok}"}

        with pytest.raises(WebSocketDisconnect), client.websocket_connect(
            "ws://127.0.0.1:8765/ws/events",
            headers={"Host": "127.0.0.1:8765"},
        ):
            pass
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(
            "ws://127.0.0.1:8765/ws/events",
            headers={
                "Host": "127.0.0.1:8765",
                "Authorization": f"Bearer {tok}",
                "Origin": "https://evil.example",
            },
        ):
            pass

        ws_headers = {"Host": "127.0.0.1:8765", "Authorization": f"Bearer {tok}"}
        with client.websocket_connect("ws://127.0.0.1:8765/ws/events", headers=ws_headers) as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello"
            assert hello["kill_epoch"] == 0

            hb = HeartbeatPayload(
                component="winai-worker",
                pid=999,
                session_id=1,
                kill_epoch=0,
                timestamp_ms=int(time.time() * 1000),
            )
            hb_resp = client.post(
                "/api/v1/heartbeat",
                json=hb.model_dump(mode="json"),
                headers=auth,
            )
            assert hb_resp.status_code == 200
            assert hb_resp.json()["accepted"] is True

            kill_resp = client.post(
                "/api/v1/kill",
                json={"reason": "test_trip", "triggered_by": "owner"},
                headers=auth,
            )
            assert kill_resp.status_code == 200
            assert kill_resp.json()["kill_epoch"] == 1
            assert kill_resp.json()["killed"] is True
            assert len(hook_events) == 1

            ws_kill = ws.receive_json()
            assert ws_kill["type"] == "kill_switch"
            assert ws_kill["kill_epoch"] == 1

            bad_resume = client.post("/api/v1/resume", json={"reason": "   "}, headers=auth)
            assert bad_resume.status_code == 422

            resume_resp = client.post(
                "/api/v1/resume",
                json={"reason": "all clear", "triggered_by": "owner"},
                headers=auth,
            )
            assert resume_resp.status_code == 200
            assert resume_resp.json()["kill_epoch"] == 1
            assert resume_resp.json()["killed"] is False

            ws_resume = ws.receive_json()
            assert ws_resume["type"] == "resume"

        audit_resp = client.get("/api/v1/audit", headers=auth)
        assert audit_resp.status_code == 200
        body = audit_resp.json()
        assert body["integrity_ok"] is True
        assert body["verified_count_or_error_seq"] == 2
        assert [r["action"] for r in body["records"]] == [
            "kill_switch.trip",
            "kill_switch.resume",
        ]


@pytest.mark.asyncio
async def test_worker_heartbeats_and_halts_on_epoch_bump() -> None:
    epoch = {"value": 3}
    daemon_chan, worker_chan = InMemoryDuplexChannel.create_pair(
        b"w" * 32,
        expected_kill_epoch_fn=lambda: epoch["value"],
    )
    job = MockJobObjectGuard()
    halted_reasons: list[str] = []
    worker = WorkerRuntime(
        channel=worker_chan,
        epoch_provider=lambda: epoch["value"],
        config=WorkerConfig(heartbeat_interval_seconds=0.01),
        job_guard=job,
        on_halt=halted_reasons.append,
    )

    async with daemon_chan, worker_chan:
        outcome = await worker.run(max_ticks=2, receive_timeout=0.01)
        assert outcome == "completed"
        assert worker.heartbeats_sent == 2
        hb1 = await daemon_chan.receive(timeout=1.0)
        hb2 = await daemon_chan.receive(timeout=1.0)
        assert hb1.msg_type == "heartbeat"
        assert hb2.msg_type == "heartbeat"
        assert hb1.kill_epoch == 3

        epoch["value"] = 4
        with pytest.raises(WorkerHaltedError):
            worker.check_kill_epoch()
        assert worker.halted is True
        assert job.terminated is True
        assert halted_reasons[0].startswith("kill_epoch_changed:3->4")


@pytest.mark.asyncio
async def test_worker_halts_on_tampered_frame_and_kill_message() -> None:
    daemon_chan, worker_chan = InMemoryDuplexChannel.create_pair(b"t" * 32)
    job1 = MockJobObjectGuard()
    worker1 = WorkerRuntime(
        channel=worker_chan,
        epoch_provider=lambda: 0,
        job_guard=job1,
    )
    async with daemon_chan, worker_chan:
        await daemon_chan.inject_raw_frame(HEADER_STRUCT.pack(4) + b"nope")
        alive = await worker1.tick(receive_timeout=0.2)
        assert alive is False
        assert worker1.halted is True
        assert job1.terminated is True
        assert worker1.halt_reason.startswith("ipc_security_failure:")

    daemon_chan2, worker_chan2 = InMemoryDuplexChannel.create_pair(b"u" * 32)
    job2 = MockJobObjectGuard()
    worker2 = WorkerRuntime(
        channel=worker_chan2,
        epoch_provider=lambda: 0,
        job_guard=job2,
    )
    async with daemon_chan2, worker_chan2:
        kill_env = IpcEnvelope(
            msg_id="k1",
            msg_type="kill",
            sender="winai-daemon",
            kill_epoch=0,
            seq=1,
            nonce="kill-nonce-00001",
            timestamp_ms=int(time.time() * 1000),
            payload={"reason": "hotkey"},
        )
        await daemon_chan2.send(kill_env)
        await asyncio.sleep(0)
        alive2 = await worker2.tick(receive_timeout=0.2)
        assert alive2 is False
        assert worker2.halt_reason == "kill_message:hotkey"
        assert job2.terminated is True
