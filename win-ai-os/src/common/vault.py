"""Subprocess-only Secret Broker, DPAPI backend, and multi-secret scrubber."""

from __future__ import annotations

import base64
import ctypes
import importlib
import os
import re
import sys
import threading
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from ctypes import wintypes
from pathlib import Path
from typing import Any

_SECRET_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$")
_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_REDACTED = "[REDACTED]"
_MIN_LITERAL_SCRUB_LEN = 6

_SCRUB_REGEXES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
    ),
    re.compile(r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bcf[au]t_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}=*"),
)


class SecretVaultError(RuntimeError):
    """Raised on secret vault validation, DPAPI, or lookup failures."""


def _validate_secret_name(name: str) -> str:
    if not _SECRET_NAME_RE.match(name):
        raise SecretVaultError("invalid secret name")
    return name


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(plaintext: bytes) -> bytes:
    if sys.platform != "win32":
        raise SecretVaultError("Windows DPAPI backend is unavailable on this platform")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    in_blob = _DataBlob(len(plaintext), buf)
    out_blob = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise SecretVaultError(f"CryptProtectData failed with error {ctypes.GetLastError()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes) -> bytes:
    if sys.platform != "win32":
        raise SecretVaultError("Windows DPAPI backend is unavailable on this platform")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    in_blob = _DataBlob(len(ciphertext), buf)
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise SecretVaultError(f"CryptUnprotectData failed with error {ctypes.GetLastError()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


class SecretBackend(ABC):
    """Abstract storage backend holding encrypted or isolated secret values."""

    @abstractmethod
    def put(self, name: str, value: str) -> None:
        """Persist a secret under name."""

    @abstractmethod
    def get(self, name: str) -> str | None:
        """Retrieve a secret value for internal broker injection only."""

    @abstractmethod
    def delete(self, name: str) -> bool:
        """Delete a secret by name; return True if an entry existed."""

    @abstractmethod
    def exists(self, name: str) -> bool:
        """Return True if a secret with name exists."""

    @abstractmethod
    def list_names(self) -> tuple[str, ...]:
        """Return sorted secret names without exposing any secret values."""


class InMemorySecretBackend(SecretBackend):
    """Thread-safe in-memory backend intended for unit tests and ephemeral runs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._items: dict[str, bytearray] = {}

    def put(self, name: str, value: str) -> None:
        _validate_secret_name(name)
        with self._lock:
            self._items[name] = bytearray(value.encode("utf-8"))

    def get(self, name: str) -> str | None:
        _validate_secret_name(name)
        with self._lock:
            raw = self._items.get(name)
            return None if raw is None else bytes(raw).decode("utf-8")

    def delete(self, name: str) -> bool:
        _validate_secret_name(name)
        with self._lock:
            raw = self._items.pop(name, None)
            if raw is None:
                return False
            for idx in range(len(raw)):
                raw[idx] = 0
            return True

    def exists(self, name: str) -> bool:
        _validate_secret_name(name)
        with self._lock:
            return name in self._items

    def list_names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._items))

    def __repr__(self) -> str:
        return f"<InMemorySecretBackend count={len(self._items)}>"


class DpapiSecretBackend(SecretBackend):
    """Windows user-scoped DPAPI backend storing encrypted blobs per secret name."""

    def __init__(self, storage_dir: Path | str) -> None:
        self._storage_dir = Path(storage_dir)
        self._lock = threading.RLock()
        self._storage_dir.mkdir(parents=True, exist_ok=True)

    def _blob_path(self, name: str) -> Path:
        _validate_secret_name(name)
        candidate = (self._storage_dir / f"{name}.dpapi").resolve()
        if candidate.parent != self._storage_dir.resolve():
            raise SecretVaultError("secret storage path escapes vault directory")
        return candidate

    def put(self, name: str, value: str) -> None:
        path = self._blob_path(name)
        ciphertext = _dpapi_protect(value.encode("utf-8"))
        encoded = base64.b64encode(ciphertext)
        tmp = path.with_suffix(".dpapi.tmp")
        with self._lock:
            tmp.write_bytes(encoded)
            os.replace(tmp, path)

    def get(self, name: str) -> str | None:
        path = self._blob_path(name)
        with self._lock:
            if not path.is_file():
                return None
            encoded = path.read_bytes()
        ciphertext = base64.b64decode(encoded)
        return _dpapi_unprotect(ciphertext).decode("utf-8")

    def delete(self, name: str) -> bool:
        path = self._blob_path(name)
        with self._lock:
            if not path.is_file():
                return False
            path.unlink()
            return True

    def exists(self, name: str) -> bool:
        return self._blob_path(name).is_file()

    def list_names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(p.stem for p in self._storage_dir.glob("*.dpapi")))

    def __repr__(self) -> str:
        return f"<DpapiSecretBackend dir={self._storage_dir.name!r} count={len(self.list_names())}>"


class KeyringSecretBackend(SecretBackend):
    """Optional keyring adapter; raises SecretVaultError when keyring is absent."""

    def __init__(self, service_name: str = "win-ai-os") -> None:
        try:
            self._keyring: Any = importlib.import_module("keyring")
        except ImportError as exc:
            raise SecretVaultError("optional dependency 'keyring' is not installed") from exc
        self._service_name = service_name
        self._lock = threading.RLock()
        self._names: set[str] = set()

    def put(self, name: str, value: str) -> None:
        _validate_secret_name(name)
        with self._lock:
            self._keyring.set_password(self._service_name, name, value)
            self._names.add(name)

    def get(self, name: str) -> str | None:
        _validate_secret_name(name)
        val = self._keyring.get_password(self._service_name, name)
        return str(val) if val is not None else None

    def delete(self, name: str) -> bool:
        _validate_secret_name(name)
        with self._lock:
            existed = self.exists(name)
            if existed:
                self._keyring.delete_password(self._service_name, name)
                self._names.discard(name)
            return existed

    def exists(self, name: str) -> bool:
        return self.get(name) is not None

    def list_names(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._names))

    def __repr__(self) -> str:
        return f"<KeyringSecretBackend service={self._service_name!r} count={len(self._names)}>"


class SecretScrubber:
    """Multi-secret literal and regex redactor preventing plaintext secret egress."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._literals: list[str] = []

    def register(self, secret_value: str) -> None:
        """Register a literal secret value for redaction."""
        if len(secret_value) < _MIN_LITERAL_SCRUB_LEN:
            return
        with self._lock:
            if secret_value not in self._literals:
                self._literals.append(secret_value)
                self._literals.sort(key=len, reverse=True)

    def remove(self, secret_value: str) -> None:
        """Remove a previously registered literal secret value."""
        with self._lock:
            if secret_value in self._literals:
                self._literals.remove(secret_value)

    def scrub(self, text: str) -> str:
        """Redact all registered literals and known token patterns in text."""
        result = text
        with self._lock:
            literals = tuple(self._literals)
        for literal in literals:
            if literal in result:
                result = result.replace(literal, _REDACTED)
        for pattern in _SCRUB_REGEXES:
            result = pattern.sub(_REDACTED, result)
        return result

    def scrub_obj(self, value: Any) -> Any:
        """Recursively scrub strings inside mappings, lists, and tuples."""
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, Mapping):
            return {k: self.scrub_obj(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.scrub_obj(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.scrub_obj(item) for item in value)
        return value

    def __repr__(self) -> str:
        with self._lock:
            count = len(self._literals)
        return f"<SecretScrubber registered_count={count}>"


class SecretBroker:
    """Least-privilege broker exposing metadata only and ephemeral child envs."""

    def __init__(
        self,
        backend: SecretBackend | None = None,
        scrubber: SecretScrubber | None = None,
    ) -> None:
        self._backend: SecretBackend = backend if backend is not None else InMemorySecretBackend()
        self._scrubber: SecretScrubber = scrubber if scrubber is not None else SecretScrubber()

    @property
    def scrubber(self) -> SecretScrubber:
        """Return the broker-managed SecretScrubber."""
        return self._scrubber

    def store(self, name: str, value: str) -> None:
        """Store a non-empty secret value and register it with the scrubber."""
        _validate_secret_name(name)
        if not value:
            raise SecretVaultError("secret value must not be empty")
        old = self._backend.get(name)
        self._backend.put(name, value)
        if old is not None and old != value:
            self._scrubber.remove(old)
        self._scrubber.register(value)

    def delete(self, name: str) -> bool:
        """Delete a secret by name and unregister its literal from the scrubber."""
        _validate_secret_name(name)
        old = self._backend.get(name)
        removed = self._backend.delete(name)
        if old is not None:
            self._scrubber.remove(old)
        return removed

    def has(self, name: str) -> bool:
        """Check whether a secret exists without exposing its value."""
        return self._backend.exists(_validate_secret_name(name))

    def list_names(self) -> tuple[str, ...]:
        """Return stored secret names only; never returns values."""
        return self._backend.list_names()

    def scrub(self, text: str) -> str:
        """Redact known literals and token patterns from text."""
        return self._scrubber.scrub(text)

    def scrub_obj(self, value: Any) -> Any:
        """Recursively redact secrets inside structured values."""
        return self._scrubber.scrub_obj(value)

    def build_subprocess_env(
        self,
        allowed_names: Sequence[str],
        base_env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        """Build an ephemeral child process env containing only allowlisted secrets."""
        env: dict[str, str] = {} if base_env is None else dict(base_env)
        for name in allowed_names:
            _validate_secret_name(name)
            secret_value = self._backend.get(name)
            if secret_value is None:
                raise SecretVaultError(f"requested secret is missing: {name}")
            self._scrubber.register(secret_value)
            env[name] = secret_value
        return env

    def __repr__(self) -> str:
        name = type(self._backend).__name__
        return f"<SecretBroker backend={name} count={len(self.list_names())}>"
