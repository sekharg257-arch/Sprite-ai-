from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Iterator


class UltronError(RuntimeError):
    """OpenUltron backend is unreachable or returned an error."""


class UltronClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8000", timeout: float = 120.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._model: str | None = None

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, bytes]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise UltronError(f"HTTP {exc.code} {path}: {body[:400]}") from exc
        except urllib.error.URLError as exc:
            raise UltronError(f"Cannot reach Ultron at {url}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise UltronError(f"Timed out contacting {url}") from exc

    def health(self) -> dict[str, Any]:
        last: Exception | None = None
        for path in ("/health", "/v1/health", "/api/health"):
            try:
                status, body = self._request("GET", path, timeout=3.0)
                if status == 200:
                    try:
                        return json.loads(body or b"{}")
                    except json.JSONDecodeError:
                        return {"status": "ok"}
            except UltronError as exc:
                last = exc
        raise last or UltronError("No health endpoint responded")

    def models(self) -> list[dict[str, Any]]:
        _, body = self._request("GET", "/v1/models")
        try:
            data = json.loads(body)
            return list(data.get("data", [])) if isinstance(data, dict) else []
        except json.JSONDecodeError as exc:
            raise UltronError("Malformed /v1/models response") from exc

    def default_model(self) -> str:
        if self._model:
            return self._model
        models = self.models()
        if not models:
            raise UltronError(
                "No models available. Pull one (e.g. `ollama pull qwen3.5:2b`) "
                "and run `ultron doctor`."
            )
        first = models[0]
        self._model = first.get("id") or first.get("name") or "default"
        return self._model

    def chat(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        stream: bool = False,
    ) -> str | Iterator[str]:
        payload: dict[str, Any] = {
            "model": model or self.default_model(),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if stream:
            payload["stream"] = True
            return self._stream_chat(payload)
        payload["stream"] = False
        _, body = self._request("POST", "/v1/chat/completions", payload)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise UltronError("Malformed chat completion response") from exc
        if isinstance(data, dict) and "error" in data:
            raise UltronError(str(data["error"]))
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise UltronError("Unexpected chat completion shape") from exc

    def _stream_chat(self, payload: dict[str, Any]) -> Iterator[str]:
        url = f"{self.base_url}/v1/chat/completions"
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), method="POST"
        )
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "text/event-stream")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    choices = obj.get("choices") if isinstance(obj, dict) else None
                    if not choices:
                        continue
                    delta = choices[0].get("delta") if isinstance(choices[0], dict) else {}
                    content = delta.get("content") if isinstance(delta, dict) else None
                    if content:
                        yield content
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise UltronError(f"HTTP {exc.code} while streaming: {body[:400]}") from exc
        except urllib.error.URLError as exc:
            raise UltronError(f"Cannot reach Ultron at {url}: {exc.reason}") from exc
