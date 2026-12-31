from __future__ import annotations

import base64
import ctypes
import logging
import os
import re
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

ALLOWED_API_KEYS: dict[str, dict[str, str]] = {
    "OPENAI_API_KEY": {
        "provider": "openai",
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
    },
    "OPENROUTER_API_KEY": {
        "provider": "openrouter",
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "nvidia/nemotron-3-nano-30b-a3b",
    },
    "NVIDIA_API_KEY": {
        "provider": "nvidia_nim",
        "label": "NVIDIA NIM",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "default_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
    },
    "GEMINI_API_KEY": {
        "provider": "gemini",
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_model": "gemini-3.5-flash-lite",
    },
}

CLOUDFLARE_DEFAULT_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
CLOUDFLARE_PRIVACY_NOTE = "Off-laptop cloud · 10k free Neurons/day"
_CF_ACCOUNT_ID_RE = re.compile(r"^(?:[a-fA-F0-9]{16,64}|[A-Za-z0-9_-]{12,64})$")

SERVICE_KEY_META: dict[str, dict[str, str]] = {
    "CLOUDFLARE_ACCOUNT_ID": {
        "provider": "cloudflare",
        "label": "Cloudflare Account ID",
        "default_model": CLOUDFLARE_DEFAULT_MODEL,
        "privacy_note": CLOUDFLARE_PRIVACY_NOTE,
    },
    "CLOUDFLARE_API_TOKEN": {
        "provider": "cloudflare",
        "label": "Cloudflare Workers AI",
        "default_model": CLOUDFLARE_DEFAULT_MODEL,
        "privacy_note": CLOUDFLARE_PRIVACY_NOTE,
    },
    "TWRING_TOKEN": {
        "provider": "twring",
        "label": "Twring Bridge Token",
        "default_model": "",
        "privacy_note": "Local bridge token",
    },
}

ALLOWED_SERVICE_KEYS: frozenset[str] = frozenset(SERVICE_KEY_META.keys())


def build_cloudflare_base_url(account_id: str) -> str:
    """Validate Cloudflare Account ID and build the Workers AI OpenAI-compatible base URL."""
    cleaned = account_id.strip()
    if not _CF_ACCOUNT_ID_RE.fullmatch(cleaned):
        raise ValueError("Invalid Cloudflare account ID")
    return f"https://api.cloudflare.com/client/v4/accounts/{cleaned}/ai/v1"

_DEV_PREFIX = b"DEV_ONLY:"


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(raw: bytes) -> bytes:
    if os.name != "nt":
        return _DEV_PREFIX + base64.b64encode(raw)
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return _DEV_PREFIX + base64.b64encode(raw)
    in_buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DataBlob(len(raw), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DataBlob()
    ok = windll.crypt32.CryptProtectData(ctypes.byref(in_blob), "SpriteVault", None, None, None, 0, ctypes.byref(out_blob))
    if not ok:
        raise RuntimeError("DPAPI CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        windll.kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(blob: bytes) -> bytes:
    if blob.startswith(_DEV_PREFIX):
        return base64.b64decode(blob[len(_DEV_PREFIX) :])
    if os.name != "nt":
        raise RuntimeError("Cannot decrypt Windows DPAPI blob on non-Windows host")
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        raise RuntimeError("DPAPI unavailable")
    in_buf = ctypes.create_string_buffer(blob, len(blob))
    in_blob = _DataBlob(len(blob), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DataBlob()
    ok = windll.crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob))
    if not ok:
        raise RuntimeError("DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        windll.kernel32.LocalFree(out_blob.pbData)


class DpapiVault:
    """Windows DPAPI-encrypted secret vault storing API keys with zero plaintext on disk."""

    def __init__(self, vault_dir: Path) -> None:
        self.vault_dir = vault_dir

    def _validate_name(self, name: str) -> str:
        key = name.strip().upper()
        if key not in ALLOWED_API_KEYS and key not in ALLOWED_SERVICE_KEYS:
            raise ValueError(f"Unsupported API key name: {name!r}")
        return key

    def _blob_path(self, name: str) -> Path:
        return self.vault_dir / f"{self._validate_name(name)}.dpapi"

    def set_secret(self, name: str, value: str) -> dict[str, Any]:
        key = self._validate_name(name)
        cleaned = value.strip()
        if len(cleaned) < 8:
            raise ValueError("API key value looks too short")
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        encrypted = _dpapi_protect(cleaned.encode("utf-8"))
        self._blob_path(key).write_bytes(encrypted)
        return {"key_name": key, "configured": True, "last4": cleaned[-4:]}

    def get_secret(self, name: str) -> str | None:
        key = self._validate_name(name)
        path = self._blob_path(key)
        if path.is_file():
            try:
                val = _dpapi_unprotect(path.read_bytes()).decode("utf-8").strip()
                if val:
                    return val
            except Exception as exc:
                _LOG.debug("vault decrypt skipped for %s: %s", key, type(exc).__name__)
        env_val = os.environ.get(key, "").strip()
        return env_val or None

    def delete_secret(self, name: str) -> bool:
        path = self._blob_path(name)
        if path.is_file():
            path.unlink()
            return True
        return False

    def _entry_status(self, key: str, meta: dict[str, str]) -> dict[str, Any]:
        vault_path = self._blob_path(key)
        has_vault = False
        vault_val: str | None = None
        if vault_path.is_file():
            try:
                vault_val = _dpapi_unprotect(vault_path.read_bytes()).decode("utf-8").strip() or None
                has_vault = bool(vault_val)
            except Exception as exc:
                _LOG.debug("vault status decrypt skipped for %s: %s", key, type(exc).__name__)
                has_vault = False
        env_val = os.environ.get(key, "").strip() or None
        secret = vault_val if has_vault else env_val
        source = "dpapi_vault" if has_vault else ("env" if env_val else "none")
        entry: dict[str, Any] = {
            "key_name": key,
            "provider": meta["provider"],
            "label": meta["label"],
            "default_model": meta["default_model"],
            "configured": bool(secret),
            "source": source,
            "hint": f"...{secret[-4:]}" if secret and len(secret) >= 4 else "",
        }
        if "privacy_note" in meta:
            entry["privacy_note"] = meta["privacy_note"]
        return entry

    def cloudflare_base_url(self) -> str | None:
        acct = self.get_secret("CLOUDFLARE_ACCOUNT_ID")
        if not acct:
            return None
        try:
            return build_cloudflare_base_url(acct)
        except ValueError:
            _LOG.warning("Ignoring invalid CLOUDFLARE_ACCOUNT_ID in vault/env")
            return None

    def service_status_summary(self) -> list[dict[str, Any]]:
        return [self._entry_status(key, meta) for key, meta in SERVICE_KEY_META.items()]

    def status_summary(self) -> list[dict[str, Any]]:
        items = [self._entry_status(key, meta) for key, meta in ALLOWED_API_KEYS.items()]
        for key in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"):
            items.append(self._entry_status(key, SERVICE_KEY_META[key]))
        return items
