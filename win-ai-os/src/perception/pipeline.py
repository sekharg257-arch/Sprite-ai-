"""CPU-only perception pipeline with fail-closed pre-ingestion privacy filtering."""

from __future__ import annotations

import re
import threading
import uuid
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Sequence
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from common.config import PrivacyExclusionsConfig
from common.schemas import TaintLevel
from common.vault import SecretScrubber
from memory.episodic_store import EpisodicStore
from memory.working_context import WorkingContextBuffer, WorkingSnapshot

_HOST_TOKEN_RE = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_DEFAULT_MAX_ITEMS = 10


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _compile_glob_regex(pattern: str) -> re.Pattern[str]:
    normalized = pattern.replace("\\", "/")
    parts: list[str] = []
    idx = 0
    length = len(normalized)
    while idx < length:
        if normalized.startswith("**/", idx):
            parts.append("(?:.*/)?")
            idx += 3
        elif normalized.startswith("**", idx):
            parts.append(".*")
            idx += 2
        elif normalized[idx] == "*":
            parts.append("[^/]*")
            idx += 1
        elif normalized[idx] == "?":
            parts.append("[^/]")
            idx += 1
        else:
            parts.append(re.escape(normalized[idx]))
            idx += 1
    return re.compile(f"^{''.join(parts)}$", re.IGNORECASE)


def _extract_host_candidates(url_or_domain: str) -> tuple[str, ...]:
    raw = url_or_domain.strip()
    if not raw:
        return ()
    candidates: list[str] = []
    probe = raw if "://" in raw else f"https://{raw}"
    parsed = urlsplit(probe)
    if parsed.hostname:
        candidates.append(parsed.hostname.lower().rstrip("."))
    for match in _HOST_TOKEN_RE.findall(raw):
        host = match.lower().rstrip(".")
        if host not in candidates:
            candidates.append(host)
    return tuple(candidates)


class PerceptionEventKind(StrEnum):
    """Perception event stream categories."""

    FILE_CHANGE = "file_change"
    WINDOW_EVENT = "window_event"
    ETW_EVENT = "etw_event"
    DXGI_FRAME = "dxgi_frame"
    VAD_SPEECH = "vad_speech"


class PerceptionEvent(BaseModel):
    """Immutable perception event emitted by an event source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    kind: PerceptionEventKind
    source: str = Field(min_length=1)
    ts: datetime = Field(default_factory=_utc_now)
    app: str = ""
    window_title: str = ""
    url: str = ""
    path: str = ""
    clipboard_text: str = ""
    summary: str = ""
    taint: TaintLevel = TaintLevel.UNTRUSTED_FILE
    tags: tuple[str, ...] = ()
    metadata: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class PrivacyFilter:
    """Fail-closed pre-ingestion privacy gate that never stores matched content."""

    def __init__(self, config: PrivacyExclusionsConfig) -> None:
        self._config = config
        self._excluded_processes = frozenset(name.lower() for name in config.excluded_processes)
        self._title_patterns = tuple(
            re.compile(pattern) for pattern in config.excluded_window_title_patterns
        )
        self._domain_patterns = tuple(
            re.compile(pattern) for pattern in config.excluded_url_domain_patterns
        )
        self._path_patterns = tuple(
            _compile_glob_regex(glob) for glob in config.excluded_path_globs
        )
        self._clipboard_patterns = tuple(
            re.compile(pattern) for pattern in config.excluded_clipboard_patterns
        )
        self._lock = threading.RLock()
        self._redacted_count = 0

    @property
    def redacted_count(self) -> int:
        """Number of events or fields blocked/redacted without retaining content."""
        with self._lock:
            return self._redacted_count

    def record_redacted(self, count: int = 1) -> None:
        """Increment redacted counter safely without recording matched text."""
        if count <= 0:
            return
        with self._lock:
            self._redacted_count += count

    def is_app_excluded(self, app: str) -> bool:
        """Return True if process name matches an excluded executable."""
        cleaned = app.strip()
        if not cleaned:
            return False
        basename = PureWindowsPath(cleaned).name.lower()
        if basename in self._excluded_processes:
            return True
        return "." not in basename and f"{basename}.exe" in self._excluded_processes

    def is_window_title_excluded(self, title: str) -> bool:
        """Return True if window title matches any excluded regex."""
        if not title:
            return False
        return any(pattern.search(title) is not None for pattern in self._title_patterns)

    def is_window_excluded(self, app: str, title: str) -> bool:
        """Return True if foreground identity is excluded or missing under fail-closed mode."""
        if self._config.fail_closed and not app.strip():
            return True
        if self.is_app_excluded(app):
            return True
        return self.is_window_title_excluded(title)

    def is_domain_excluded(self, url_or_domain: str) -> bool:
        """Return True if any hostname extracted from url_or_domain matches exclusion rules."""
        hosts = _extract_host_candidates(url_or_domain)
        if not hosts:
            return False
        return any(
            pattern.search(host) is not None
            for host in hosts
            for pattern in self._domain_patterns
        )

    def is_path_excluded(self, path: str) -> bool:
        """Return True if normalized path matches any excluded secret-file glob."""
        cleaned = path.strip()
        if not cleaned:
            return False
        normalized = cleaned.replace("\\", "/")
        return any(pattern.match(normalized) is not None for pattern in self._path_patterns)

    def is_clipboard_excluded(self, text: str) -> bool:
        """Return True if clipboard text matches any excluded secret signature."""
        if not text:
            return False
        return any(pattern.search(text) is not None for pattern in self._clipboard_patterns)

    def _is_event_excluded(self, event: PerceptionEvent) -> bool:
        if event.kind in (PerceptionEventKind.WINDOW_EVENT, PerceptionEventKind.DXGI_FRAME):
            if self.is_window_excluded(event.app, event.window_title):
                return True
        elif self.is_app_excluded(event.app) or self.is_window_title_excluded(event.window_title):
            return True
        if self.is_domain_excluded(event.url):
            return True
        if self.is_path_excluded(event.path):
            return True
        return self.is_clipboard_excluded(event.clipboard_text)

    def filter_event(self, event: PerceptionEvent) -> PerceptionEvent | None:
        """Return event if permitted; otherwise increment redacted_count and return None."""
        if self._is_event_excluded(event):
            self.record_redacted(1)
            return None
        return event


class PerceptionSource(ABC):
    """Abstract base for all CPU-only perception event sources."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable source identifier."""

    @property
    @abstractmethod
    def kind(self) -> PerceptionEventKind:
        """Event stream kind produced by this source."""

    @abstractmethod
    def poll(self) -> list[PerceptionEvent]:
        """Drain and return currently available events without blocking."""


class FileWatcherSource(PerceptionSource, ABC):
    """Abstract NTFS USN journal / ReadDirectoryChangesW file-change source."""

    @property
    def kind(self) -> PerceptionEventKind:
        return PerceptionEventKind.FILE_CHANGE


class WinEventSource(PerceptionSource, ABC):
    """Abstract Windows SetWinEventHook foreground/focus event source."""

    @property
    def kind(self) -> PerceptionEventKind:
        return PerceptionEventKind.WINDOW_EVENT


class EtwSource(PerceptionSource, ABC):
    """Abstract Event Tracing for Windows (ETW) process/telemetry event source."""

    @property
    def kind(self) -> PerceptionEventKind:
        return PerceptionEventKind.ETW_EVENT


class DxgiFrameSource(PerceptionSource, ABC):
    """Abstract DXGI Desktop Duplication metadata/OCR diff source (no raw disk frames)."""

    @property
    def kind(self) -> PerceptionEventKind:
        return PerceptionEventKind.DXGI_FRAME


class SileroVadSource(PerceptionSource, ABC):
    """Abstract CPU-only Silero VAD speech-activity event source."""

    @property
    def kind(self) -> PerceptionEventKind:
        return PerceptionEventKind.VAD_SPEECH


class _QueuedSourceMixin:
    def __init__(self, name: str = "mock") -> None:
        self._name = name
        self._queue: deque[PerceptionEvent] = deque()
        self._lock = threading.RLock()

    @property
    def name(self) -> str:
        return self._name

    def emit(self, event: PerceptionEvent) -> None:
        with self._lock:
            self._queue.append(event)

    def poll(self) -> list[PerceptionEvent]:
        with self._lock:
            items = list(self._queue)
            self._queue.clear()
        return items


class MockFileWatcherSource(_QueuedSourceMixin, FileWatcherSource):
    """In-memory mock for NTFS USN / ReadDirectoryChangesW file events."""


class MockWinEventSource(_QueuedSourceMixin, WinEventSource):
    """In-memory mock for Windows foreground/window focus events."""


class MockEtwSource(_QueuedSourceMixin, EtwSource):
    """In-memory mock for ETW telemetry events."""


class MockDxgiFrameSource(_QueuedSourceMixin, DxgiFrameSource):
    """In-memory mock for DXGI frame-diff OCR/metadata events."""


class MockSileroVadSource(_QueuedSourceMixin, SileroVadSource):
    """In-memory mock for CPU-only Silero VAD speech events."""


class PipelineStats(BaseModel):
    """Counters summarizing PerceptionPipeline execution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ingested: int
    dropped_privacy: int
    emitted_snapshots: int
    emitted_episodes: int


class PerceptionPipeline:
    """Unifies perception sources behind privacy filtering, scrubbing, and memory sinks."""

    def __init__(
        self,
        *,
        sources: Sequence[PerceptionSource],
        privacy_filter: PrivacyFilter,
        working_context: WorkingContextBuffer | None = None,
        episodic_store: EpisodicStore | None = None,
        scrubber: SecretScrubber | None = None,
        run_id: str = "perception",
    ) -> None:
        self._sources = tuple(sources)
        self._privacy_filter = privacy_filter
        self._working_context = working_context
        self._episodic_store = episodic_store
        self._scrubber = scrubber if scrubber is not None else SecretScrubber()
        self._run_id = self._scrubber.scrub(run_id)
        self._lock = threading.RLock()
        self._active_app = ""
        self._active_window = ""
        self._open_tabs: deque[str] = deque(maxlen=_DEFAULT_MAX_ITEMS)
        self._recent_files: deque[str] = deque(maxlen=_DEFAULT_MAX_ITEMS)
        self._clipboard_preview = ""
        self._ingested = 0
        self._dropped_privacy = 0
        self._emitted_snapshots = 0
        self._emitted_episodes = 0

    @property
    def redacted_count(self) -> int:
        """Total count reported by the attached PrivacyFilter."""
        return self._privacy_filter.redacted_count

    def stats(self) -> PipelineStats:
        """Return immutable counters for ingested, dropped, and emitted items."""
        with self._lock:
            return PipelineStats(
                ingested=self._ingested,
                dropped_privacy=self._dropped_privacy,
                emitted_snapshots=self._emitted_snapshots,
                emitted_episodes=self._emitted_episodes,
            )

    def _scrub_event(self, event: PerceptionEvent) -> PerceptionEvent:
        clean_meta: dict[str, str | int | float | bool | None] = self._scrubber.scrub_obj(
            dict(event.metadata)
        )
        return event.model_copy(
            update={
                "app": self._scrubber.scrub(event.app),
                "window_title": self._scrubber.scrub(event.window_title),
                "url": self._scrubber.scrub(event.url),
                "path": self._scrubber.scrub(event.path),
                "clipboard_text": self._scrubber.scrub(event.clipboard_text),
                "summary": self._scrubber.scrub(event.summary),
                "tags": tuple(self._scrubber.scrub(tag) for tag in event.tags),
                "metadata": clean_meta,
            }
        )

    def _update_context_state(self, event: PerceptionEvent) -> WorkingSnapshot | None:
        with self._lock:
            if event.app:
                self._active_app = event.app
            if event.window_title:
                self._active_window = event.window_title
            if event.url and event.url not in self._open_tabs:
                self._open_tabs.append(event.url)
            if event.path and event.path not in self._recent_files:
                self._recent_files.append(event.path)
            if event.clipboard_text:
                self._clipboard_preview = event.clipboard_text
            if not self._active_app:
                return None
            return WorkingSnapshot(
                active_window=self._active_window,
                active_app=self._active_app,
                open_tabs=tuple(self._open_tabs),
                recent_files=tuple(self._recent_files),
                clipboard_preview=self._clipboard_preview,
                ts=event.ts,
                taint=event.taint,
            )

    def _ingest_event(self, event: PerceptionEvent) -> PerceptionEvent | None:
        allowed = self._privacy_filter.filter_event(event)
        if allowed is None:
            with self._lock:
                self._dropped_privacy += 1
            return None
        clean = self._scrub_event(allowed)
        with self._lock:
            self._ingested += 1
        snapshot = self._update_context_state(clean)
        if snapshot is not None and self._working_context is not None:
            stored = self._working_context.push(snapshot)
            if stored is not None:
                with self._lock:
                    self._emitted_snapshots += 1
        if self._episodic_store is not None:
            summary = clean.summary or clean.window_title or clean.path or clean.url
            self._episodic_store.record(
                run_id=self._run_id,
                actor=clean.source,
                action=clean.kind.value,
                outcome="ingested",
                summary=summary,
                tags=clean.tags or (clean.kind.value,),
                taint=clean.taint,
                created_at=clean.ts,
            )
            with self._lock:
                self._emitted_episodes += 1
        return clean

    def poll_once(self) -> list[PerceptionEvent]:
        """Poll all sources once, dropping excluded events before scrubbing or storage."""
        accepted: list[PerceptionEvent] = []
        for source in self._sources:
            for event in source.poll():
                clean = self._ingest_event(event)
                if clean is not None:
                    accepted.append(clean)
        return accepted
