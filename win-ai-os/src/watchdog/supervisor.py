"""Watchdog deadman monitor, atomic kill_epoch revocation, Job Object, and hotkey spec."""

from __future__ import annotations

import ctypes
import json
import os
import sqlite3
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from ctypes import wintypes
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator

from common.schemas import HeartbeatPayload, KillState, canonical_json_bytes

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

_KILL_DDL = """
CREATE TABLE IF NOT EXISTS kill_switch_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    kill_epoch INTEGER NOT NULL,
    killed INTEGER NOT NULL,
    reason TEXT NOT NULL,
    triggered_by TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
"""


class KillSwitchError(RuntimeError):
    """Raised when persistent kill-switch storage is missing or corrupted."""


class HeartbeatStatus(StrEnum):
    """Health classification for supervised daemon/worker components."""

    HEALTHY = "healthy"
    STALE = "stale"
    UNKNOWN = "unknown"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _atomic_write_json(path: Path, data: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    raw = canonical_json_bytes(data)
    with tmp_path.open("wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, path)


class KillSwitchEpoch:
    """Atomic file + SQLite WAL(FULL) monotonic kill_epoch global revocation store."""

    def __init__(
        self,
        *,
        state_file: Path | str | None = None,
        db_path: Path | str | None = None,
    ) -> None:
        if state_file is None and db_path is None:
            raise KillSwitchError("at least one of state_file or db_path is required")
        self._state_file = Path(state_file) if state_file is not None else None
        self._db_path = Path(db_path) if db_path is not None else None
        self._lock = threading.RLock()
        self._listeners: list[Callable[[KillState], None]] = []
        self._conn: sqlite3.Connection | None = None
        if self._db_path is not None:
            self._init_db(self._db_path)
        self._state = self._load_initial_state()
        self._persist(self._state)

    def _init_db(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.executescript(_KILL_DDL)
        conn.commit()
        self._conn = conn

    def _read_file_state(self) -> KillState | None:
        if self._state_file is None or not self._state_file.is_file():
            return None
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            return KillState.model_validate(data)
        except Exception as exc:
            raise KillSwitchError(f"corrupted kill_epoch state file: {exc}") from exc

    def _read_db_state(self) -> KillState | None:
        if self._conn is None:
            return None
        row = self._conn.execute("SELECT * FROM kill_switch_state WHERE id = 1").fetchone()
        if row is None:
            return None
        return KillState(
            kill_epoch=int(row["kill_epoch"]),
            killed=bool(row["killed"]),
            reason=str(row["reason"]),
            triggered_by=str(row["triggered_by"]),
            updated_at_utc=str(row["updated_at_utc"]),
        )

    def _load_initial_state(self) -> KillState:
        file_state = self._read_file_state()
        db_state = self._read_db_state()
        if file_state is None and db_state is not None:
            return db_state
        if db_state is None and file_state is not None:
            return file_state
        if file_state is None or db_state is None:
            return KillState(kill_epoch=0, killed=False, updated_at_utc=_utc_now_iso())
        return file_state if file_state.kill_epoch >= db_state.kill_epoch else db_state

    def _persist(self, state: KillState) -> None:
        if self._conn is not None:
            self._conn.execute(
                """
                INSERT INTO kill_switch_state (
                    id, kill_epoch, killed, reason, triggered_by, updated_at_utc
                ) VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    kill_epoch = excluded.kill_epoch,
                    killed = excluded.killed,
                    reason = excluded.reason,
                    triggered_by = excluded.triggered_by,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (
                    state.kill_epoch,
                    int(state.killed),
                    state.reason,
                    state.triggered_by,
                    state.updated_at_utc,
                ),
            )
            self._conn.commit()
        if self._state_file is not None:
            _atomic_write_json(self._state_file, state.model_dump(mode="json"))

    @property
    def current_epoch(self) -> int:
        """Return the current monotonic kill_epoch integer."""
        with self._lock:
            return self._state.kill_epoch

    def state(self) -> KillState:
        """Return the current immutable KillState snapshot."""
        with self._lock:
            return self._state

    def add_listener(self, callback: Callable[[KillState], None]) -> None:
        """Register a listener invoked whenever kill_epoch changes."""
        with self._lock:
            self._listeners.append(callback)

    def bump(self, reason: str, triggered_by: str = "owner") -> KillState:
        """Atomically increment kill_epoch for O(1) global lease/worker revocation."""
        clean_reason = reason.strip() or "unspecified_kill"
        with self._lock:
            next_state = KillState(
                kill_epoch=self._state.kill_epoch + 1,
                killed=True,
                reason=clean_reason,
                triggered_by=triggered_by.strip() or "owner",
                updated_at_utc=_utc_now_iso(),
            )
            self._persist(next_state)
            self._state = next_state
            listeners = tuple(self._listeners)
        for listener in listeners:
            listener(next_state)
        return next_state

    def resume(self, reason: str, triggered_by: str = "owner") -> KillState:
        """Clear killed flag while preserving the incremented kill_epoch."""
        clean_reason = reason.strip()
        if not clean_reason:
            raise KillSwitchError("resume requires an explicit non-empty reason")
        with self._lock:
            next_state = KillState(
                kill_epoch=self._state.kill_epoch,
                killed=False,
                reason=clean_reason,
                triggered_by=triggered_by.strip() or "owner",
                updated_at_utc=_utc_now_iso(),
            )
            self._persist(next_state)
            self._state = next_state
            listeners = tuple(self._listeners)
        for listener in listeners:
            listener(next_state)
        return next_state

    def close(self) -> None:
        """Close the SQLite backing connection if open."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None


class HeartbeatMonitor:
    """Tracks component heartbeats, detects STALE lapses, and computes restart backoff."""

    def __init__(
        self,
        *,
        deadman_timeout_seconds: float = 5.0,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 30.0,
    ) -> None:
        if deadman_timeout_seconds <= 0:
            raise ValueError("deadman_timeout_seconds must be > 0")
        self._timeout = deadman_timeout_seconds
        self._base_backoff = base_backoff_seconds
        self._max_backoff = max_backoff_seconds
        self._lock = threading.Lock()
        self._last_seen: dict[str, tuple[float, HeartbeatPayload]] = {}
        self._restart_attempts: dict[str, int] = {}

    def record(self, payload: HeartbeatPayload, now_monotonic: float | None = None) -> None:
        """Record a component heartbeat and reset backoff on healthy status."""
        now = time.monotonic() if now_monotonic is None else now_monotonic
        with self._lock:
            self._last_seen[payload.component] = (now, payload)
            if payload.status == "healthy":
                self._restart_attempts[payload.component] = 0

    def status(self, component: str, now_monotonic: float | None = None) -> HeartbeatStatus:
        """Classify a component's current liveness state."""
        now = time.monotonic() if now_monotonic is None else now_monotonic
        with self._lock:
            entry = self._last_seen.get(component)
            if entry is None:
                return HeartbeatStatus.UNKNOWN
            seen_at, payload = entry
            if payload.status == "halted" or (now - seen_at) > self._timeout:
                return HeartbeatStatus.STALE
            return HeartbeatStatus.HEALTHY

    def check_all(self, now_monotonic: float | None = None) -> dict[str, HeartbeatStatus]:
        """Return liveness status for all tracked components."""
        with self._lock:
            names = tuple(self._last_seen)
        return {name: self.status(name, now_monotonic=now_monotonic) for name in names}

    def stale_components(self, now_monotonic: float | None = None) -> list[str]:
        """Return sorted component names currently marked STALE."""
        statuses = self.check_all(now_monotonic=now_monotonic)
        return sorted(name for name, state in statuses.items() if state == HeartbeatStatus.STALE)

    def next_restart_delay(self, component: str) -> float:
        """Compute capped exponential restart backoff delay for a component."""
        with self._lock:
            attempt = self._restart_attempts.get(component, 0)
            self._restart_attempts[component] = attempt + 1
        delay = float(self._base_backoff * (2**attempt))
        return min(self._max_backoff, delay)

    def get_last_heartbeat(self, component: str) -> HeartbeatPayload | None:
        """Return the last recorded HeartbeatPayload for a component."""
        with self._lock:
            entry = self._last_seen.get(component)
            return None if entry is None else entry[1]


class JobObjectGuard(ABC):
    """Abstract child-process containment enforcing kill-on-close semantics."""

    @property
    @abstractmethod
    def closed(self) -> bool:
        """Return True once the job object has been closed."""

    @abstractmethod
    def assign_pid(self, pid: int) -> None:
        """Assign an existing process ID to the job object."""

    @abstractmethod
    def terminate(self) -> None:
        """Terminate all processes inside the job object and close it."""

    @abstractmethod
    def close(self) -> None:
        """Close the job object handle."""


class MockJobObjectGuard(JobObjectGuard):
    """In-memory JobObjectGuard stub for unit tests and non-Windows hosts."""

    def __init__(self) -> None:
        self.assigned_pids: list[int] = []
        self.terminated = False
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def assign_pid(self, pid: int) -> None:
        if pid < 1:
            raise ValueError("pid must be >= 1")
        if self._closed:
            raise KillSwitchError("cannot assign PID to closed JobObjectGuard")
        self.assigned_pids.append(pid)

    def terminate(self) -> None:
        self.terminated = True
        self._closed = True

    def close(self) -> None:
        self._closed = True


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _BasicLimitInfo(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimitInfo(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInfo),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class WindowsJobObjectGuard(JobObjectGuard):
    """Windows Job Object guard setting JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise KillSwitchError("Windows Job Objects are unavailable on this platform")
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise KillSwitchError(f"CreateJobObjectW failed: {ctypes.GetLastError()}")
        info = _ExtendedLimitInfo()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(handle)
            raise KillSwitchError(f"SetInformationJobObject failed: {ctypes.GetLastError()}")
        self._handle: int | None = int(handle)

    @property
    def closed(self) -> bool:
        return self._handle is None

    def assign_pid(self, pid: int) -> None:
        if self._handle is None:
            raise KillSwitchError("job object is closed")
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, ctypes.c_int, wintypes.DWORD]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        proc = kernel32.OpenProcess(0x0101, False, pid)
        if not proc:
            raise KillSwitchError(f"OpenProcess failed for pid {pid}: {ctypes.GetLastError()}")
        try:
            if not kernel32.AssignProcessToJobObject(self._handle, proc):
                raise KillSwitchError(
                    f"AssignProcessToJobObject failed: {ctypes.GetLastError()}"
                )
        finally:
            kernel32.CloseHandle(proc)

    def terminate(self) -> None:
        if self._handle is not None:
            kernel32 = ctypes.windll.kernel32
            kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            kernel32.TerminateJobObject.restype = ctypes.c_int
            kernel32.TerminateJobObject(self._handle, 1)
            self.close()

    def close(self) -> None:
        if self._handle is not None:
            kernel32 = ctypes.windll.kernel32
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.CloseHandle(self._handle)
            self._handle = None


class KillHotkeySpec(BaseModel):
    """Global emergency kill-switch hotkey specification."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    modifiers: tuple[str, ...] = ("Ctrl", "Alt", "Shift")
    key: str = "K"

    @field_validator("key")
    @classmethod
    def _validate_key(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("hotkey key must not be blank")
        return clean

    @property
    def combo(self) -> str:
        """Return canonical human-readable hotkey string."""
        return "+".join((*self.modifiers, self.key))


def register_kill_hotkey_listener(
    spec: KillHotkeySpec,
    on_trigger: Callable[[], None],
    backend: Callable[[KillHotkeySpec, Callable[[], None]], Callable[[], None]] | None = None,
) -> Callable[[], None]:
    """Optionally register a non-blocking kill-switch hotkey listener."""
    if backend is None:
        return lambda: None
    return backend(spec, on_trigger)
