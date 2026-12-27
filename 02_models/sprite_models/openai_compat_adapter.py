from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx

from sprite_core.policy import redact_secrets
from sprite_models.port import ModelPort

_LOG = logging.getLogger(__name__)


class OpenAICompatAdapter(ModelPort):
    """Unified adapter for OpenRouter, NVIDIA NIM (Nemotron 3 Nano), vLLM, SGLang, llama.cpp."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key_env: str = "OPENROUTER_API_KEY",
        timeout_seconds: float = 60.0,
        key_provider: Callable[[], str | None] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key_env = api_key_env
        self.timeout_seconds = timeout_seconds
        self._key_provider = key_provider

    def _api_key(self) -> str:
        if self._key_provider is not None:
            val = self._key_provider()
            if val:
                return val.strip()
        return os.environ.get(self.api_key_env, "").strip()

    def has_key(self) -> bool:
        return bool(self._api_key())

    async def generate(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        key = self._api_key()
        if not key:
            raise RuntimeError(f"Missing API key environment variable: {self.api_key_env}")
        safe_msgs = [{"role": m["role"], "content": redact_secrets(m["content"])} for m in messages]
        payload = {
            "model": kwargs.get("model", self.model),
            "messages": safe_msgs,
            "temperature": kwargs.get("temperature", 0.2),
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
            if resp.status_code == 429:
                retry_after = (resp.headers.get("retry-after") or "").strip()[:32]
                _LOG.warning(
                    "OpenAI-compatible endpoint returned HTTP 429 (model=%s, retry_after=%s)",
                    payload["model"],
                    retry_after or "unspecified",
                )
            resp.raise_for_status()
            data = resp.json()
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
            "ok": bool(self._api_key()),
            "base_url": self.base_url,
            "model": self.model,
            "key_env": self.api_key_env,
        }
