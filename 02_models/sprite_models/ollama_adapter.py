from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx

from sprite_models.port import ModelPort


class OllamaAdapter(ModelPort):
    """Loopback Ollama adapter with explicit keep_alive VRAM eviction."""

    def __init__(
        self,
        model: str = "qwen3.5:2b",
        host: str = "http://127.0.0.1:11434",
        keep_alive: str = "3m",
        num_ctx: int = 4096,
        timeout_seconds: float = 60.0,
    ) -> None:
        self.model = model
        self.host = host.rstrip("/")
        self.keep_alive = keep_alive
        self.num_ctx = num_ctx
        self.timeout_seconds = timeout_seconds

    async def generate(self, messages: list[dict[str, str]], **kwargs: Any) -> str:
        target_model = kwargs.get("model", self.model)
        req_ctx = int(kwargs.get("num_ctx", self.num_ctx))
        attempts = (
            (target_model, req_ctx, False),
            (target_model, min(req_ctx, 4096), None),
        )
        last_exc: Exception | None = None
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            for model, nctx, think_flag in attempts:
                payload: dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    "stream": False,
                    "keep_alive": kwargs.get("keep_alive", self.keep_alive),
                    "options": {"num_ctx": nctx, "main_gpu": 0},
                }
                if think_flag is not None:
                    payload["think"] = think_flag
                resp = await client.post(f"{self.host}/api/chat", json=payload)
                if resp.status_code == 400:
                    body = ""
                    try:
                        body = str(resp.json().get("error") or resp.text)[:240]
                    except Exception:
                        body = resp.text[:240]
                    last_exc = RuntimeError(f"Ollama 400 for model '{model}' (num_ctx={nctx}): {body}")
                    continue
                resp.raise_for_status()
                data = resp.json()
                return str((data.get("message") or {}).get("content", ""))
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Ollama request failed")

    async def stream(self, messages: list[dict[str, str]], **kwargs: Any) -> AsyncIterator[str]:
        text = await self.generate(messages, **kwargs)
        yield text
        await asyncio.sleep(0)

    async def unload(self, model: str | None = None) -> dict[str, Any]:
        """Force VRAM eviction (keep_alive=0) before GPU voice sidecars bind VRAM."""
        payload = {"model": model or self.model, "prompt": "", "keep_alive": 0}
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(f"{self.host}/api/generate", json=payload)
            resp.raise_for_status()
            return {"unloaded": model or self.model, "status_code": resp.status_code}

    async def list_models(self) -> list[str]:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{self.host}/api/tags")
            resp.raise_for_status()
            return [str(m.get("name", "")) for m in resp.json().get("models", []) if m.get("name")]

    async def health(self) -> dict[str, Any]:
        try:
            models = await self.list_models()
            return {"ok": True, "host": self.host, "model": self.model, "models": models}
        except Exception as exc:
            return {"ok": False, "host": self.host, "error": str(exc)}
