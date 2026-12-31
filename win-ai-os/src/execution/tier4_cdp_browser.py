"""Tier 4 CDP browser automation with isolated tab teardown and mandatory UNTRUSTED_WEB taint."""

from __future__ import annotations

import importlib
import secrets
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict

from common.schemas import SideEffectClass, TaintedValue, TaintLevel, ToolContract
from execution.mcp_mesh import (
    SecurityDeniedError,
    TargetNotFoundError,
    TierUnavailableError,
    ToolDefinition,
)

_DEFAULT_MAX_AX_CHARS = 12_000
_ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AxSnapshot(_FrozenModel):
    """Browser AXTree snapshot where every web-origin field carries UNTRUSTED_WEB taint."""

    url: TaintedValue[str]
    title: TaintedValue[str]
    ax_text: TaintedValue[str]
    node_count: int


class BrowserRunResult(_FrozenModel):
    """Result returned by an isolated Tier 4 CDP browser visit."""

    context_id: str
    tab_id: str
    snapshot: AxSnapshot
    torn_down: bool


def _validate_url(url: str, allow_origins: frozenset[str] | None) -> str:
    parsed = urlparse(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES or not parsed.netloc:
        raise SecurityDeniedError(f"disallowed browser URL scheme: {url!r}")
    origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    if allow_origins is not None and origin not in {o.lower() for o in allow_origins}:
        raise SecurityDeniedError(f"browser origin not allowlisted: {origin}")
    return url


def _tag_untrusted_web(value: str, *, context_id: str, tab_id: str, url: str) -> TaintedValue[str]:
    return TaintedValue[str](
        value=value,
        taint=TaintLevel.UNTRUSTED_WEB,
        source=f"cdp:{context_id}:{tab_id}",
        provenance=(url,),
    )


class BrowserBackend(ABC):
    """Abstract Tier 4 CDP browser backend enforcing isolated context/tab lifecycle."""

    @abstractmethod
    def create_isolated_context(self) -> str:
        """Create a fresh ephemeral browser context and return context_id."""

    @abstractmethod
    def open_tab(self, context_id: str, url: str) -> str:
        """Open a tab inside context_id and navigate to url."""

    @abstractmethod
    def extract_ax_snapshot(self, context_id: str, tab_id: str) -> tuple[str, str, str, int]:
        """Extract (url, title, ax_text, node_count) from the tab."""

    @abstractmethod
    def close_tab(self, context_id: str, tab_id: str) -> None:
        """Close the tab inside context_id."""

    @abstractmethod
    def close_context(self, context_id: str) -> None:
        """Destroy the ephemeral browser context."""


class MockBrowserBackend(BrowserBackend):
    """Deterministic CDP browser backend recording context/tab lifecycle and teardown."""

    def __init__(
        self,
        pages: Mapping[str, tuple[str, str, int]] | None = None,
        *,
        fail_on_extract: bool = False,
    ) -> None:
        self._pages: dict[str, tuple[str, str, int]] = dict(pages or {})
        self._fail_on_extract = fail_on_extract
        self.active_contexts: set[str] = set()
        self.active_tabs: dict[str, tuple[str, str]] = {}
        self.closed_contexts: list[str] = []
        self.closed_tabs: list[str] = []

    def seed_page(self, url: str, title: str, ax_text: str, node_count: int = 12) -> None:
        """Register a canned page returned by extract_ax_snapshot."""
        self._pages[url] = (title, ax_text, node_count)

    def create_isolated_context(self) -> str:
        context_id = f"ctx-{secrets.token_hex(6)}"
        self.active_contexts.add(context_id)
        return context_id

    def open_tab(self, context_id: str, url: str) -> str:
        if context_id not in self.active_contexts:
            raise TargetNotFoundError(f"browser context not found: {context_id}")
        if url not in self._pages:
            raise TargetNotFoundError(f"page not found in mock browser: {url}")
        tab_id = f"tab-{secrets.token_hex(6)}"
        self.active_tabs[tab_id] = (context_id, url)
        return tab_id

    def extract_ax_snapshot(self, context_id: str, tab_id: str) -> tuple[str, str, str, int]:
        if self._fail_on_extract:
            raise TierUnavailableError("simulated CDP snapshot failure")
        entry = self.active_tabs.get(tab_id)
        if entry is None or entry[0] != context_id:
            raise TargetNotFoundError(f"browser tab not found: {tab_id}")
        url = entry[1]
        title, ax_text, node_count = self._pages[url]
        return url, title, ax_text, node_count

    def close_tab(self, context_id: str, tab_id: str) -> None:
        entry = self.active_tabs.get(tab_id)
        if entry is not None and entry[0] == context_id:
            del self.active_tabs[tab_id]
            self.closed_tabs.append(tab_id)

    def close_context(self, context_id: str) -> None:
        if context_id in self.active_contexts:
            self.active_contexts.remove(context_id)
            self.closed_contexts.append(context_id)


class PlaywrightCdpBackend(BrowserBackend):
    """Playwright CDP adapter lazily importing playwright.sync_api."""

    def __init__(self, cdp_endpoint: str = "http://127.0.0.1:9222") -> None:
        self._cdp_endpoint = cdp_endpoint
        self._playwright: Any = None
        self._browser: Any = None
        self._contexts: dict[str, Any] = {}
        self._tabs: dict[str, tuple[str, Any]] = {}

    def _ensure_browser(self) -> Any:
        if self._browser is not None:
            return self._browser
        try:
            sync_api = importlib.import_module("playwright.sync_api")
        except ImportError as exc:
            raise TierUnavailableError("playwright package not installed for Tier 4 CDP") from exc
        self._playwright = sync_api.sync_playwright().start()
        self._browser = self._playwright.chromium.connect_over_cdp(self._cdp_endpoint)
        return self._browser

    def create_isolated_context(self) -> str:
        browser = self._ensure_browser()
        ctx_id = f"ctx-{secrets.token_hex(6)}"
        self._contexts[ctx_id] = browser.new_context()
        return ctx_id

    def open_tab(self, context_id: str, url: str) -> str:
        ctx = self._contexts.get(context_id)
        if ctx is None:
            raise TargetNotFoundError(f"CDP context missing: {context_id}")
        page = ctx.new_page()
        page.goto(url, wait_until="domcontentloaded")
        tab_id = f"tab-{secrets.token_hex(6)}"
        self._tabs[tab_id] = (context_id, page)
        return tab_id

    def extract_ax_snapshot(self, context_id: str, tab_id: str) -> tuple[str, str, str, int]:
        entry = self._tabs.get(tab_id)
        if entry is None or entry[0] != context_id:
            raise TargetNotFoundError(f"CDP tab missing: {tab_id}")
        page = entry[1]
        snap = page.accessibility.snapshot() or {}
        ax_text = str(snap)
        children = snap.get("children", []) if isinstance(snap, dict) else []
        return str(page.url), str(page.title()), ax_text, len(children) + 1

    def close_tab(self, context_id: str, tab_id: str) -> None:
        entry = self._tabs.pop(tab_id, None)
        if entry is not None and entry[0] == context_id:
            entry[1].close()

    def close_context(self, context_id: str) -> None:
        ctx = self._contexts.pop(context_id, None)
        if ctx is not None:
            ctx.close()


class CdpBrowserRunner:
    """Isolated tab runner enforcing cleanup and mandatory TaintLevel.UNTRUSTED_WEB tagging."""

    def __init__(
        self,
        backend: BrowserBackend,
        *,
        max_ax_chars: int = _DEFAULT_MAX_AX_CHARS,
        allow_origins: frozenset[str] | None = None,
    ) -> None:
        self._backend = backend
        self._max_ax_chars = max_ax_chars
        self._allow_origins = allow_origins

    def run_isolated(
        self,
        url: str,
        *,
        allow_origins: frozenset[str] | None = None,
    ) -> BrowserRunResult:
        """Open url in an ephemeral context/tab, extract tainted AX snapshot, and tear down."""
        effective_origins = allow_origins if allow_origins is not None else self._allow_origins
        clean_url = _validate_url(url, effective_origins)
        context_id = self._backend.create_isolated_context()
        tab_id = ""
        torn_down = False
        try:
            tab_id = self._backend.open_tab(context_id, clean_url)
            final_url, title, ax_text, node_count = self._backend.extract_ax_snapshot(
                context_id, tab_id
            )
            bounded_text = ax_text[: self._max_ax_chars]
            snapshot = AxSnapshot(
                url=_tag_untrusted_web(
                    final_url, context_id=context_id, tab_id=tab_id, url=clean_url
                ),
                title=_tag_untrusted_web(
                    title, context_id=context_id, tab_id=tab_id, url=clean_url
                ),
                ax_text=_tag_untrusted_web(
                    bounded_text, context_id=context_id, tab_id=tab_id, url=clean_url
                ),
                node_count=node_count,
            )
        finally:
            if tab_id:
                self._backend.close_tab(context_id, tab_id)
            self._backend.close_context(context_id)
            torn_down = True
        return BrowserRunResult(
            context_id=context_id,
            tab_id=tab_id,
            snapshot=snapshot,
            torn_down=torn_down,
        )

    def as_tool_definitions(self) -> tuple[ToolDefinition, ...]:
        """Expose Tier 4 CDP fetch tool returning TaintedValue tagged UNTRUSTED_WEB."""
        contract = ToolContract(
            name="tier4.cdp_read_ax",
            side_effect_class=SideEffectClass.READ,
            pre_condition="URL uses http/https and origin is allowed",
            post_condition="ephemeral tab/context torn down and content tagged UNTRUSTED_WEB",
            rollback_hint="ephemeral read-only tab already closed",
        )

        def _execute(args: Mapping[str, Any]) -> TaintedValue[dict[str, Any]]:
            result = self.run_isolated(str(args["url"]))
            return TaintedValue[dict[str, Any]](
                value=result.model_dump(mode="json"),
                taint=TaintLevel.UNTRUSTED_WEB,
                source=f"cdp:{result.context_id}:{result.tab_id}",
                provenance=(result.snapshot.url.value,),
            )

        return (ToolDefinition(contract=contract, execute=_execute, tier=4),)
