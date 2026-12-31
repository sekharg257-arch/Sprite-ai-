from __future__ import annotations

import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx

from sprite_core.policy import redact_secrets
from sprite_models.port import ModelPort

_LOG = logging.getLogger(__name__)


def _parse_retry_after(raw: str, default_seconds: float) -> float:
    cleaned = raw.strip()
    if cleaned:
        try:
            return max(5.0, min(600.0, float(cleaned)))
        except ValueError:
            pass
    return max(0.0, min(600.0, float(default_seconds)))


class OpenAICompatAdapter(ModelPort):
    """Unified adapter for OpenRouter, NVIDIA NIM, Cloudflare Workers AI, vLLM, SGLang, llama.cpp."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key_env: str = "OPENROUTER_API_KEY",
        timeout_seconds: float = 60.0,
        key_provider: Callable[[], str | None] | None = None,
        base_url_provider: Callable[[], str | None] | None = None,
        cooldown_seconds: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key_env = api_key_env
        self.timeout_seconds = timeout_seconds
        self._key_provider = key_provider
        self._base_url_provider = base_url_provider
        self.cooldown_seconds = cooldown_seconds
        self._cooldown_until: float = 0.0

    def _resolved_base_url(self) -> str:
        if self._base_url_provider is not None:
            val = self._base_url_provider()
            if val and val.strip():
                return val.strip().rstrip("/")
        return self.base_url

    def _api_key(self) -> str:
        if self._key_provider is not None:
            val = self._key_provider()
            if val:
                return val.strip()
        return os.environ.get(self.api_key_env, "").strip()

    def is_cooling(self) -> bool:
        return time.monotonic() < self._cooldown_until

    def has_key(self) -> bool:
        return bool(self._api_key()) and bool(self._resolved_base_url())

    def _sanitize_error(self, exc: Exception, key: str) -> str:
        msg = redact_secrets(str(exc))
        if key and key in msg:
            msg = msg.replace(key, "[REDACTED]")
        return msg

    async def generate(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        if self.is_cooling():
            raise RuntimeError("provider_cooling_429")
        key = self._api_key()
        if not key:
            raise RuntimeError(f"Missing API key environment variable: {self.api_key_env}")
        base_url = self._resolved_base_url()
        if not base_url:
            raise RuntimeError("Missing base_url for OpenAI-compatible provider")
        safe_msgs = [{"role": m["role"], "content": redact_secrets(m["content"])} for m in messages]
        payload = {
            "model": kwargs.get("model", self.model),
            "messages": safe_msgs,
            "temperature": kwargs.get("temperature", 0.2),
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                resp = await client.post(f"{base_url}/chat/completions", json=payload, headers=headers)
                if resp.status_code == 429:
                    retry_after = (resp.headers.get("retry-after") or "").strip()[:32]
                    wait_s = _parse_retry_after(retry_after, self.cooldown_seconds)
                    self._cooldown_until = time.monotonic() + wait_s
                    _LOG.warning(
                        "OpenAI-compatible endpoint returned HTTP 429 (model=%s, retry_after=%s, cooldown_s=%.0f)",
                        payload["model"],
                        retry_after or "unspecified",
                        wait_s,
                    )
                    resp.raise_for_status()
                    raise RuntimeError("provider_cooling_429")
                resp.raise_for_status()
                data = resp.json()
        except RuntimeError:
            raise
        except Exception as exc:
            redacted = self._sanitize_error(exc, key)
            if redacted != str(exc):
                raise RuntimeError(redacted) from None
            raise
        choices = data.get("choices") or []
        if not choices:
            return ""
        raw_content = (choices[0].get("message") or {}).get("content")
        return "" if raw_content is None else str(raw_content)

    async def stream(self, messages: list[dict[str, str]], **kwargs: Any) -> AsyncIterator[str]:
        yield await self.generate(messages, **kwargs)

    async def list_models(self) -> list[str]:
        return [self.model]

    async def health(self) -> dict[str, Any]:
        return {
            "ok": self.has_key() and not self.is_cooling(),
            "base_url": self._resolved_base_url(),
            "model": self.model,
            "key_env": self.api_key_env,
            "cooling": self.is_cooling(),
        }
