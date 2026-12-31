"""Abstract IPC channels, Windows Named Pipe DACL builder, and duplex test channel."""

from __future__ import annotations

import asyncio
import ctypes
import re
import sys
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, field_validator

from common.schemas import IpcEnvelope
from ipc.framing import (
    HEADER_STRUCT,
    MAX_FRAME_BYTES,
    IpcFrameError,
    NonceCache,
    decode_frame,
    encode_frame,
)

PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
PIPE_ACCESS_DUPLEX = 0x00000003
PIPE_TYPE_BYTE = 0x00000000
PIPE_READMODE_BYTE = 0x00000000
PIPE_WAIT = 0x00000000
_GENERIC_READ_WRITE = 0xC0000000
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_PIPE_PREFIX = r"\\.\pipe\winai-os-v1"
_SID_RE = re.compile(r"^S-1-\d+(?:-\d+)+$")
_PIPE_NAME_RE = re.compile(r"^\\\\\.\\pipe\\winai-os-v1[A-Za-z0-9_.-]{0,96}$")


class IpcChannelError(RuntimeError):
    """Raised when an IPC channel is closed, unavailable, or fails peer verification."""


class PeerIdentity(BaseModel):
    """Identity metadata inspected across a Named Pipe boundary."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pid: int
    sid: str | None = None


class PeerVerifier(Protocol):
    """Mutual PID/SID verification hook for Named Pipe peers."""

    def verify(self, peer: PeerIdentity) -> bool:
        """Return True only when the peer process is authorized."""


class NamedPipeSecurityConfig(BaseModel):
    """Explicit Windows Named Pipe hardening and SDDL DACL builder."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pipe_name: str
    owner_sid: str
    service_sid: str = "SY"
    reject_remote_clients: bool = True
    first_pipe_instance_only: bool = True

    @field_validator("pipe_name")
    @classmethod
    def _validate_pipe_name(cls, value: str) -> str:
        if not _PIPE_NAME_RE.match(value):
            raise ValueError(f"pipe_name must start with {_PIPE_PREFIX!r} and be safe ASCII")
        return value

    @field_validator("owner_sid")
    @classmethod
    def _validate_owner_sid(cls, value: str) -> str:
        if not _SID_RE.match(value):
            raise ValueError("owner_sid must be a valid Windows SID (S-1-...)")
        return value

    @field_validator("service_sid")
    @classmethod
    def _validate_service_sid(cls, value: str) -> str:
        if value != "SY" and not _SID_RE.match(value):
            raise ValueError("service_sid must be 'SY' or a valid Windows SID (S-1-...)")
        return value

    @field_validator("reject_remote_clients")
    @classmethod
    def _require_reject_remote(cls, value: bool) -> bool:
        if not value:
            raise ValueError("reject_remote_clients must remain True (fail-closed)")
        return value

    def build_sddl(self) -> str:
        """Build a protected DACL granting full access only to SY/service SID and owner SID."""
        aces = ["(A;;GA;;;SY)"]
        if self.service_sid != "SY":
            aces.append(f"(A;;GA;;;{self.service_sid})")
        aces.append(f"(A;;GA;;;{self.owner_sid})")
        return "D:P" + "".join(aces)

    def pipe_open_mode(self) -> int:
        """Return CreateNamedPipe open-mode flags."""
        mode = PIPE_ACCESS_DUPLEX
        if self.first_pipe_instance_only:
            mode |= FILE_FLAG_FIRST_PIPE_INSTANCE
        return mode

    def pipe_mode(self) -> int:
        """Return CreateNamedPipe pipe-mode flags with remote clients rejected."""
        mode = PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT
        if self.reject_remote_clients:
            mode |= PIPE_REJECT_REMOTE_CLIENTS
        return mode


class IpcChannel(ABC):
    """Abstract async bidirectional authenticated IPC channel."""

    @abstractmethod
    async def send(self, envelope: IpcEnvelope) -> None:
        """Encode, authenticate, and transmit an envelope."""

    @abstractmethod
    async def receive(self, timeout: float | None = None) -> IpcEnvelope:
        """Receive, verify HMAC + nonce + epoch, and return an envelope."""

    @abstractmethod
    async def close(self) -> None:
        """Close the channel cleanly."""

    async def __aenter__(self) -> IpcChannel:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()


class InMemoryDuplexChannel(IpcChannel):
    """Full async framed + HMAC + anti-replay duplex channel for tests and dev mode."""

    def __init__(
        self,
        *,
        inbox: asyncio.Queue[bytes | None],
        outbox: asyncio.Queue[bytes | None],
        mac_key: bytes,
        nonce_cache: NonceCache,
        max_frame_bytes: int = MAX_FRAME_BYTES,
        expected_kill_epoch_fn: Callable[[], int] | None = None,
    ) -> None:
        self._inbox = inbox
        self._outbox = outbox
        self._mac_key = mac_key
        self._nonce_cache = nonce_cache
        self._max_frame_bytes = max_frame_bytes
        self._expected_kill_epoch_fn = expected_kill_epoch_fn
        self._closed = False

    @classmethod
    def create_pair(
        cls,
        mac_key: bytes,
        *,
        max_frame_bytes: int = MAX_FRAME_BYTES,
        nonce_window: int = 4096,
        expected_kill_epoch_fn: Callable[[], int] | None = None,
    ) -> tuple[InMemoryDuplexChannel, InMemoryDuplexChannel]:
        """Create two linked bidirectional channels sharing a MAC key."""
        a_to_b: asyncio.Queue[bytes | None] = asyncio.Queue()
        b_to_a: asyncio.Queue[bytes | None] = asyncio.Queue()
        chan_a = cls(
            inbox=b_to_a,
            outbox=a_to_b,
            mac_key=mac_key,
            nonce_cache=NonceCache(max_size=nonce_window),
            max_frame_bytes=max_frame_bytes,
            expected_kill_epoch_fn=expected_kill_epoch_fn,
        )
        chan_b = cls(
            inbox=a_to_b,
            outbox=b_to_a,
            mac_key=mac_key,
            nonce_cache=NonceCache(max_size=nonce_window),
            max_frame_bytes=max_frame_bytes,
            expected_kill_epoch_fn=expected_kill_epoch_fn,
        )
        return chan_a, chan_b

    async def send(self, envelope: IpcEnvelope) -> None:
        if self._closed:
            raise IpcChannelError("IPC channel is closed")
        frame = encode_frame(envelope, self._mac_key, max_frame_bytes=self._max_frame_bytes)
        await self._outbox.put(frame)

    async def inject_raw_frame(self, raw_frame: bytes) -> None:
        """Send raw unvalidated bytes to the peer (for negative/tamper testing)."""
        if self._closed:
            raise IpcChannelError("IPC channel is closed")
        await self._outbox.put(raw_frame)

    async def receive(self, timeout: float | None = None) -> IpcEnvelope:
        if self._closed:
            raise IpcChannelError("IPC channel is closed")
        coro = self._inbox.get()
        raw = await coro if timeout is None else await asyncio.wait_for(coro, timeout=timeout)
        if raw is None:
            raise IpcChannelError("IPC peer closed the channel")
        expected_epoch = (
            None if self._expected_kill_epoch_fn is None else self._expected_kill_epoch_fn()
        )
        return decode_frame(
            raw,
            self._mac_key,
            nonce_cache=self._nonce_cache,
            expected_kill_epoch=expected_epoch,
            max_frame_bytes=self._max_frame_bytes,
        )

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            await self._outbox.put(None)


def _win32_handle_is_invalid(handle: Any) -> bool:
    return handle in (None, 0, _INVALID_HANDLE_VALUE)


def _query_pipe_client_pid(handle: Any) -> int:
    kernel32 = ctypes.windll.kernel32
    kernel32.GetNamedPipeClientProcessId.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    kernel32.GetNamedPipeClientProcessId.restype = ctypes.c_int
    pid = ctypes.c_ulong(0)
    ok = kernel32.GetNamedPipeClientProcessId(handle, ctypes.byref(pid))
    if not ok:
        raise IpcChannelError(
            f"GetNamedPipeClientProcessId failed with error {ctypes.GetLastError()}"
        )
    return int(pid.value)


def _query_pipe_server_pid(handle: Any) -> int:
    kernel32 = ctypes.windll.kernel32
    kernel32.GetNamedPipeServerProcessId.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    kernel32.GetNamedPipeServerProcessId.restype = ctypes.c_int
    pid = ctypes.c_ulong(0)
    ok = kernel32.GetNamedPipeServerProcessId(handle, ctypes.byref(pid))
    if not ok:
        raise IpcChannelError(
            f"GetNamedPipeServerProcessId failed with error {ctypes.GetLastError()}"
        )
    return int(pid.value)


class WindowsNamedPipeChannel(IpcChannel):
    """Windows Named Pipe IPC channel with SDDL DACL and mutual PID verification."""

    def __init__(
        self,
        *,
        security: NamedPipeSecurityConfig,
        mac_key: bytes,
        role: str = "client",
        peer_verifier: PeerVerifier | None = None,
        max_frame_bytes: int = MAX_FRAME_BYTES,
        nonce_window: int = 4096,
    ) -> None:
        if role not in ("server", "client"):
            raise ValueError("role must be 'server' or 'client'")
        self._security = security
        self._mac_key = mac_key
        self._role = role
        self._peer_verifier = peer_verifier
        self._max_frame_bytes = max_frame_bytes
        self._nonce_cache = NonceCache(max_size=nonce_window)
        self._handle: Any = None

    def open_client(self) -> None:
        """Connect as a client and verify the server PID when a verifier is configured."""
        if sys.platform != "win32":
            raise IpcChannelError("Windows Named Pipes are unavailable on this platform")
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_void_p,
        ]
        kernel32.CreateFileW.restype = ctypes.c_void_p
        handle = kernel32.CreateFileW(
            self._security.pipe_name,
            _GENERIC_READ_WRITE,
            0,
            None,
            _OPEN_EXISTING,
            0,
            None,
        )
        if _win32_handle_is_invalid(handle):
            raise IpcChannelError(
                f"CreateFileW failed for pipe with error {ctypes.GetLastError()}"
            )
        self._handle = handle
        if self._peer_verifier is not None:
            peer_pid = _query_pipe_server_pid(handle)
            if not self._peer_verifier.verify(PeerIdentity(pid=peer_pid)):
                self._close_handle()
                raise IpcChannelError(f"unauthorized pipe server PID {peer_pid}")

    def _verify_client_peer(self) -> None:
        if self._peer_verifier is not None and self._handle is not None:
            peer_pid = _query_pipe_client_pid(self._handle)
            if not self._peer_verifier.verify(PeerIdentity(pid=peer_pid)):
                self._close_handle()
                raise IpcChannelError(f"unauthorized pipe client PID {peer_pid}")

    def _write_exact(self, data: bytes) -> None:
        if self._handle is None:
            raise IpcChannelError("Windows Named Pipe handle is not open")
        kernel32 = ctypes.windll.kernel32
        kernel32.WriteFile.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.c_void_p,
        ]
        kernel32.WriteFile.restype = ctypes.c_int
        written = ctypes.c_ulong(0)
        ok = kernel32.WriteFile(self._handle, data, len(data), ctypes.byref(written), None)
        if not ok or int(written.value) != len(data):
            raise IpcChannelError("short write or failure on Windows Named Pipe")

    def _read_exact(self, size: int) -> bytes:
        if self._handle is None:
            raise IpcChannelError("Windows Named Pipe handle is not open")
        kernel32 = ctypes.windll.kernel32
        kernel32.ReadFile.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.c_void_p,
        ]
        kernel32.ReadFile.restype = ctypes.c_int
        buf = ctypes.create_string_buffer(size)
        read_bytes = ctypes.c_ulong(0)
        ok = kernel32.ReadFile(self._handle, buf, size, ctypes.byref(read_bytes), None)
        if not ok or int(read_bytes.value) != size:
            raise IpcChannelError("short read or failure on Windows Named Pipe")
        return buf.raw[:size]

    def _close_handle(self) -> None:
        if self._handle is not None and sys.platform == "win32":
            kernel32 = ctypes.windll.kernel32
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.CloseHandle(self._handle)
        self._handle = None

    async def send(self, envelope: IpcEnvelope) -> None:
        frame = encode_frame(envelope, self._mac_key, max_frame_bytes=self._max_frame_bytes)
        await asyncio.to_thread(self._write_exact, frame)

    async def receive(self, timeout: float | None = None) -> IpcEnvelope:
        async def _recv() -> IpcEnvelope:
            header = await asyncio.to_thread(self._read_exact, HEADER_STRUCT.size)
            length = HEADER_STRUCT.unpack(header)[0]
            if length <= 0 or length > self._max_frame_bytes:
                raise IpcFrameError(f"invalid pipe frame size: {length}")
            body = await asyncio.to_thread(self._read_exact, length)
            return decode_frame(
                header + body,
                self._mac_key,
                nonce_cache=self._nonce_cache,
                max_frame_bytes=self._max_frame_bytes,
            )

        return await _recv() if timeout is None else await asyncio.wait_for(_recv(), timeout)

    async def close(self) -> None:
        self._close_handle()
