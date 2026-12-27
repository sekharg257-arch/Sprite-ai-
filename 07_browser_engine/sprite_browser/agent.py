from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from sprite_browser.obscura_runner import ObscuraRunner
from sprite_core.policy import redact_secrets

UNTRUSTED_WEB_TAG = "untrusted_web"
ALLOWED_SCHEMES = frozenset({"http", "https"})


@dataclass(frozen=True)
class BrowserExtraction:
    """Structured browser output always tainted as untrusted_web for policy escalation."""

    url: str
    title: str
    text: str
    source_trust: str = UNTRUSTED_WEB_TAG
    engine: str = "obscura"

    def to_payload(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": redact_secrets(self.title),
            "text": redact_secrets(self.text),
            "source_trust": UNTRUSTED_WEB_TAG,
            "engine": self.engine,
        }


class BrowserPort(ABC):
    """Unified browser port decoupling SpriteCore from CDP / Chromium implementations."""

    @abstractmethod
    async def fetch_text(self, url: str) -> BrowserExtraction: ...

    @abstractmethod
    async def health(self) -> dict[str, Any]: ...


def validate_url(url: str, allowed_domains: frozenset[str] | None = None) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ALLOWED_SCHEMES or not parsed.netloc:
        raise ValueError(f"Unsupported or invalid URL: {url!r}")
    host = (parsed.hostname or "").lower()
    if allowed_domains:
        if not any(host == d or host.endswith(f".{d}") for d in allowed_domains):
            raise ValueError(f"Domain '{host}' is not in browser allowlist")
    return url.strip()


class ObscuraBrowserAgent(BrowserPort):
    """Lightweight CDP-first browser adapter tagging every page result as untrusted_web."""

    def __init__(
        self,
        runner: ObscuraRunner | None = None,
        *,
        allowed_domains: frozenset[str] | None = None,
        max_chars: int = 8000,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.runner = runner or ObscuraRunner()
        self.allowed_domains = allowed_domains
        self.max_chars = max_chars
        self.timeout_seconds = timeout_seconds

    async def health(self) -> dict[str, Any]:
        status = self.runner.status()
        status["cdp_reachable"] = False
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(f"{self.runner.config.cdp_url}/json/version")
                status["cdp_reachable"] = resp.status_code == 200
        except Exception as exc:
            status["cdp_error"] = redact_secrets(str(exc))
        return status

    async def fetch_text(self, url: str) -> BrowserExtraction:
        safe_url = validate_url(url, self.allowed_domains)
        async with httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=False) as client:
            resp = await client.get(safe_url)
            resp.raise_for_status()
            raw = resp.text[: self.max_chars]
        return BrowserExtraction(
            url=safe_url,
            title="",
            text=redact_secrets(raw),
            source_trust=UNTRUSTED_WEB_TAG,
            engine="obscura-http-fallback",
        )
