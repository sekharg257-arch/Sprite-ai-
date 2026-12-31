"""!I length-prefixed canonical JSON framing, HMAC-SHA256 auth, and anti-replay cache."""

from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import struct
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from common.schemas import IpcEnvelope, canonical_json_bytes

HEADER_STRUCT = struct.Struct("!I")
MAX_FRAME_BYTES: int = 4 * 1024 * 1024
HMAC_ALGO = "sha256"
_MAC_DOMAIN = b"winai-ipc-v1\x00"


class IpcFrameError(ValueError):
    """Base error for malformed, oversized, unauthenticated, or replayed IPC frames."""


class FrameSizeError(IpcFrameError):
    """Raised when a frame length header is zero or exceeds the configured cap."""


class FrameAuthError(IpcFrameError):
    """Raised when HMAC-SHA256 authentication fails."""


class ReplayError(IpcFrameError):
    """Raised when an IPC nonce is missing, stale, or replayed."""


class EpochMismatchError(IpcFrameError):
    """Raised when an envelope kill_epoch differs from the expected active epoch."""


def _now_ms() -> int:
    return int(time.time() * 1000)


def load_optional_msgpack_codec() -> tuple[Callable[[Any], bytes], Callable[[bytes], Any]] | None:
    """Return optional (dumps, loads) msgpack codec hooks when msgpack is installed."""
    try:
        mod: Any = importlib.import_module("msgpack")
    except ImportError:
        return None

    def _dumps(obj: Any) -> bytes:
        return bytes(mod.packb(obj, use_bin_type=True))

    def _loads(raw: bytes) -> Any:
        return mod.unpackb(raw, raw=False)

    return _dumps, _loads


def _encode_body(obj: Any, codec: str) -> bytes:
    if codec == "json":
        return canonical_json_bytes(obj)
    if codec == "msgpack":
        hooks = load_optional_msgpack_codec()
        if hooks is None:
            raise IpcFrameError("optional codec 'msgpack' is not installed")
        return hooks[0](obj)
    raise IpcFrameError(f"unsupported IPC codec: {codec!r}")


def _decode_body(raw: bytes, codec: str) -> Any:
    try:
        if codec == "json":
            return json.loads(raw.decode("utf-8"))
        if codec == "msgpack":
            hooks = load_optional_msgpack_codec()
            if hooks is None:
                raise IpcFrameError("optional codec 'msgpack' is not installed")
            return hooks[1](raw)
    except IpcFrameError:
        raise
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        raise IpcFrameError(f"failed to decode frame body: {exc}") from exc
    raise IpcFrameError(f"unsupported IPC codec: {codec!r}")


class NonceCache:
    """Thread-safe sliding anti-replay cache enforcing nonce uniqueness and freshness."""

    def __init__(
        self,
        max_size: int = 4096,
        max_age_ms: int = 300_000,
        max_future_skew_ms: int = 30_000,
    ) -> None:
        if max_size < 1:
            raise ValueError("max_size must be >= 1")
        if max_age_ms < 1:
            raise ValueError("max_age_ms must be >= 1")
        self._max_size = max_size
        self._max_age_ms = max_age_ms
        self._max_future_skew_ms = max_future_skew_ms
        self._lock = threading.Lock()
        self._seen: OrderedDict[str, int] = OrderedDict()

    def _prune(self, current_ms: int) -> None:
        cutoff = current_ms - self._max_age_ms
        stale_keys = [nonce for nonce, ts in self._seen.items() if ts < cutoff]
        for key in stale_keys:
            self._seen.pop(key, None)
        while len(self._seen) > self._max_size:
            self._seen.popitem(last=False)

    def check_and_record(
        self,
        nonce: str,
        timestamp_ms: int,
        now_ms: int | None = None,
    ) -> None:
        """Validate nonce freshness and uniqueness, recording it on success."""
        if not nonce or not nonce.strip():
            raise ReplayError("empty IPC nonce")
        current = _now_ms() if now_ms is None else now_ms
        if timestamp_ms < current - self._max_age_ms:
            raise ReplayError("stale IPC nonce timestamp")
        if timestamp_ms > current + self._max_future_skew_ms:
            raise ReplayError("future-dated IPC nonce timestamp")
        with self._lock:
            self._prune(current)
            if nonce in self._seen:
                raise ReplayError("replayed IPC nonce detected")
            self._seen[nonce] = timestamp_ms
            self._seen.move_to_end(nonce)
            if len(self._seen) > self._max_size:
                self._seen.popitem(last=False)


def compute_envelope_mac(envelope: IpcEnvelope, mac_key: bytes) -> str:
    """Compute domain-separated HMAC-SHA256 hex digest over an IpcEnvelope."""
    if not mac_key:
        raise FrameAuthError("IPC MAC key must not be empty")
    env_bytes = canonical_json_bytes(envelope.model_dump(mode="json"))
    header = struct.pack("!QQ", envelope.kill_epoch, envelope.seq)
    nonce_bytes = envelope.nonce.encode("utf-8")
    mac_input = _MAC_DOMAIN + header + nonce_bytes + b"\x00" + env_bytes
    return hmac.new(mac_key, mac_input, hashlib.sha256).hexdigest()


def extract_frame_length(header: bytes, max_frame_bytes: int = MAX_FRAME_BYTES) -> int:
    """Unpack and validate a !I 4-byte big-endian frame length header."""
    if len(header) != HEADER_STRUCT.size:
        raise FrameSizeError("incomplete IPC length header")
    (length,) = HEADER_STRUCT.unpack(header)
    if length <= 0 or length > max_frame_bytes:
        raise FrameSizeError(f"IPC frame length {length} outside [1, {max_frame_bytes}]")
    return int(length)


def encode_frame(
    envelope: IpcEnvelope,
    mac_key: bytes,
    max_frame_bytes: int = MAX_FRAME_BYTES,
    codec: str = "json",
) -> bytes:
    """Encode an IpcEnvelope into a !I length-prefixed HMAC-authenticated frame."""
    if max_frame_bytes <= 0 or max_frame_bytes > MAX_FRAME_BYTES:
        raise FrameSizeError(f"invalid max_frame_bytes: {max_frame_bytes}")
    mac = compute_envelope_mac(envelope, mac_key)
    wrapper = {"envelope": envelope.model_dump(mode="json"), "mac": mac}
    body = _encode_body(wrapper, codec)
    if len(body) > max_frame_bytes:
        raise FrameSizeError(f"encoded frame size {len(body)} exceeds cap {max_frame_bytes}")
    return HEADER_STRUCT.pack(len(body)) + body


def decode_frame_body(
    body: bytes,
    mac_key: bytes,
    *,
    nonce_cache: NonceCache | None = None,
    expected_kill_epoch: int | None = None,
    max_frame_bytes: int = MAX_FRAME_BYTES,
    codec: str = "json",
    now_ms: int | None = None,
) -> IpcEnvelope:
    """Authenticate and parse an IPC frame body (without the 4-byte length prefix)."""
    if not body or len(body) > max_frame_bytes:
        raise FrameSizeError(f"IPC frame body size {len(body)} outside [1, {max_frame_bytes}]")
    decoded = _decode_body(body, codec)
    if not isinstance(decoded, dict) or "envelope" not in decoded or "mac" not in decoded:
        raise IpcFrameError("IPC frame missing envelope or mac field")
    supplied_mac = decoded["mac"]
    if not isinstance(supplied_mac, str):
        raise FrameAuthError("IPC mac must be a string")
    try:
        envelope = IpcEnvelope.model_validate(decoded["envelope"])
    except Exception as exc:
        raise IpcFrameError(f"invalid IPC envelope: {exc}") from exc
    expected_mac = compute_envelope_mac(envelope, mac_key)
    if not hmac.compare_digest(supplied_mac, expected_mac):
        raise FrameAuthError("IPC HMAC verification failed")
    if expected_kill_epoch is not None and envelope.kill_epoch != expected_kill_epoch:
        raise EpochMismatchError(
            f"envelope kill_epoch {envelope.kill_epoch} != active {expected_kill_epoch}"
        )
    if nonce_cache is not None:
        nonce_cache.check_and_record(envelope.nonce, envelope.timestamp_ms, now_ms=now_ms)
    return envelope


def decode_frame(
    raw_frame: bytes,
    mac_key: bytes,
    *,
    nonce_cache: NonceCache | None = None,
    expected_kill_epoch: int | None = None,
    max_frame_bytes: int = MAX_FRAME_BYTES,
    codec: str = "json",
    now_ms: int | None = None,
) -> IpcEnvelope:
    """Validate !I header, frame bounds, HMAC-SHA256 tag, epoch, and nonce freshness."""
    if len(raw_frame) < HEADER_STRUCT.size:
        raise FrameSizeError("truncated IPC frame header")
    length = extract_frame_length(raw_frame[: HEADER_STRUCT.size], max_frame_bytes=max_frame_bytes)
    body = raw_frame[HEADER_STRUCT.size :]
    if len(body) != length:
        raise FrameSizeError(f"IPC frame truncated or trailing bytes: {len(body)} != {length}")
    return decode_frame_body(
        body,
        mac_key,
        nonce_cache=nonce_cache,
        expected_kill_epoch=expected_kill_epoch,
        max_frame_bytes=max_frame_bytes,
        codec=codec,
        now_ms=now_ms,
    )
