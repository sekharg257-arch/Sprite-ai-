"""Session 1+ interactive worker skeleton with fail-closed epoch and IPC checks."""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, Field

from common.schemas import HeartbeatPayload, IpcEnvelope
from ipc.framing import IpcFrameError
from ipc.named_pipe import IpcChannel, IpcChannelError
from watchdog.supervisor import JobObjectGuard


class WorkerHaltedError(RuntimeError):
    """Raised when the worker is halted due to kill_epoch change or IPC tampering."""


class WorkerConfig(BaseModel):
    """Runtime configuration for the Session 1+ interactive worker skeleton."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    component: str = Field(default="winai-worker", min_length=1, max_length=64)
    heartbeat_interval_seconds: float = Field(default=1.0, gt=0.0)
    session_id: int = Field(default=1, ge=0)
    pid: int = Field(default_factory=os.getpid, ge=1)


class WorkerRuntime:
    """Interactive worker skeleton sending heartbeats and failing closed on kill/tamper."""

    def __init__(
        self,
        *,
        channel: IpcChannel,
        epoch_provider: Callable[[], int],
        config: WorkerConfig | None = None,
        job_guard: JobObjectGuard | None = None,
        on_halt: Callable[[str], None] | None = None,
    ) -> None:
        self._channel = channel
        self._epoch_provider = epoch_provider
        self._config = config if config is not None else WorkerConfig()
        self._job_guard = job_guard
        self._on_halt = on_halt
        self._initial_epoch = epoch_provider()
        self._halted = False
        self._halt_reason = ""
        self._seq = 0
        self._heartbeats_sent = 0

    @property
    def halted(self) -> bool:
        return self._halted

    @property
    def halt_reason(self) -> str:
        return self._halt_reason

    @property
    def heartbeats_sent(self) -> int:
        return self._heartbeats_sent

    @property
    def initial_epoch(self) -> int:
        return self._initial_epoch

    def halt(self, reason: str) -> None:
        """Fail closed immediately, terminating any contained Job Object."""
        if self._halted:
            return
        self._halted = True
        self._halt_reason = reason
        if self._job_guard is not None:
            self._job_guard.terminate()
        if self._on_halt is not None:
            self._on_halt(reason)

    def check_kill_epoch(self) -> None:
        """Halt immediately if the authoritative kill_epoch changed."""
        if self._halted:
            raise WorkerHaltedError(self._halt_reason)
        observed = self._epoch_provider()
        if observed != self._initial_epoch:
            self.halt(f"kill_epoch_changed:{self._initial_epoch}->{observed}")
            raise WorkerHaltedError(self._halt_reason)

    async def send_heartbeat(self) -> HeartbeatPayload:
        """Emit a signed IPC heartbeat frame bound to the worker's active kill_epoch."""
        self.check_kill_epoch()
        now_ms = int(time.time() * 1000)
        self._seq += 1
        payload = HeartbeatPayload(
            component=self._config.component,
            pid=self._config.pid,
            session_id=self._config.session_id,
            kill_epoch=self._initial_epoch,
            status="healthy",
            timestamp_ms=now_ms,
        )
        envelope = IpcEnvelope(
            msg_id=secrets.token_hex(12),
            msg_type="heartbeat",
            sender=self._config.component,
            kill_epoch=self._initial_epoch,
            seq=self._seq,
            nonce=secrets.token_hex(16),
            timestamp_ms=now_ms,
            payload=payload.model_dump(mode="json"),
        )
        await self._channel.send(envelope)
        self._heartbeats_sent += 1
        return payload

    async def poll_once(self, timeout: float = 0.05) -> IpcEnvelope | None:
        """Poll for one IPC frame and fail closed on tamper, replay, or kill messages."""
        self.check_kill_epoch()
        try:
            envelope = await self._channel.receive(timeout=timeout)
        except TimeoutError:
            return None
        except (IpcFrameError, IpcChannelError) as exc:
            self.halt(f"ipc_security_failure:{type(exc).__name__}")
            return None
        if envelope.kill_epoch != self._initial_epoch:
            self.halt(f"envelope_kill_epoch_mismatch:{envelope.kill_epoch}")
            return None
        if envelope.msg_type == "kill":
            reason = str(envelope.payload.get("reason", "ipc_kill"))
            self.halt(f"kill_message:{reason}")
            return None
        return envelope

    async def tick(self, receive_timeout: float = 0.05) -> bool:
        """Execute one supervisor tick; return False once halted."""
        if self._halted:
            return False
        try:
            await self.send_heartbeat()
        except WorkerHaltedError:
            return False
        await self.poll_once(timeout=receive_timeout)
        return not self._halted

    async def run(self, max_ticks: int | None = None, receive_timeout: float = 0.05) -> str:
        """Run heartbeat/poll ticks until halted or max_ticks is reached."""
        ticks = 0
        while not self._halted:
            alive = await self.tick(receive_timeout=receive_timeout)
            ticks += 1
            if not alive:
                return self._halt_reason
            if max_ticks is not None and ticks >= max_ticks:
                return "completed"
            await asyncio.sleep(self._config.heartbeat_interval_seconds)
        return self._halt_reason
