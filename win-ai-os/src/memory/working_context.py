"""Bounded, redacted rolling working-context snapshot buffer."""

from __future__ import annotations

import threading
from collections import deque
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from common.schemas import TaintLevel
from common.vault import SecretScrubber

DEFAULT_MAX_SNAPSHOTS = 20
DEFAULT_MAX_CLIPBOARD_CHARS = 240


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SnapshotPrivacyFilter(Protocol):
    """Minimal privacy-gate interface consumed by WorkingContextBuffer."""

    def is_window_excluded(self, app: str, title: str) -> bool:
        """Return True if the foreground app/title must be excluded."""

    def is_domain_excluded(self, url_or_domain: str) -> bool:
        """Return True if a browser tab/URL domain must be excluded."""

    def is_path_excluded(self, path: str) -> bool:
        """Return True if a file path must be excluded."""

    def is_clipboard_excluded(self, text: str) -> bool:
        """Return True if clipboard text matches an excluded secret pattern."""

    def record_redacted(self, count: int = 1) -> None:
        """Increment the filter's redacted counter without storing content."""


class WorkingSnapshot(BaseModel):
    """Immutable, redacted snapshot of the user's immediate working context."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    active_window: str = ""
    active_app: str = ""
    open_tabs: tuple[str, ...] = ()
    recent_files: tuple[str, ...] = ()
    clipboard_preview: str = ""
    ts: datetime = Field(default_factory=_utc_now)
    taint: TaintLevel = TaintLevel.TRUSTED_OWNER


class WorkingContextBuffer:
    """Thread-safe rolling buffer storing bounded, privacy-filtered snapshots."""

    def __init__(
        self,
        max_snapshots: int = DEFAULT_MAX_SNAPSHOTS,
        scrubber: SecretScrubber | None = None,
        privacy_filter: SnapshotPrivacyFilter | None = None,
        *,
        max_clipboard_chars: int = DEFAULT_MAX_CLIPBOARD_CHARS,
    ) -> None:
        if max_snapshots < 1:
            raise ValueError("max_snapshots must be >= 1")
        if max_clipboard_chars < 0:
            raise ValueError("max_clipboard_chars must be >= 0")
        self._max_snapshots = max_snapshots
        self._max_clipboard_chars = max_clipboard_chars
        self._scrubber = scrubber if scrubber is not None else SecretScrubber()
        self._privacy_filter = privacy_filter
        self._buffer: deque[WorkingSnapshot] = deque(maxlen=max_snapshots)
        self._lock = threading.RLock()
        self._redacted_count = 0

    @property
    def max_snapshots(self) -> int:
        """Maximum number of retained snapshots."""
        return self._max_snapshots

    @property
    def redacted_count(self) -> int:
        """Total count of dropped snapshots or redacted fields seen by this buffer."""
        with self._lock:
            return self._redacted_count

    def _note_redaction(self, count: int = 1) -> None:
        if count <= 0:
            return
        with self._lock:
            self._redacted_count += count
        if self._privacy_filter is not None:
            self._privacy_filter.record_redacted(count)

    def _filter_tabs(self, tabs: tuple[str, ...]) -> tuple[str, ...]:
        kept: list[str] = []
        dropped = 0
        for tab in tabs:
            if self._privacy_filter is not None and self._privacy_filter.is_domain_excluded(tab):
                dropped += 1
                continue
            kept.append(self._scrubber.scrub(tab))
        self._note_redaction(dropped)
        return tuple(kept)

    def _filter_files(self, files: tuple[str, ...]) -> tuple[str, ...]:
        kept: list[str] = []
        dropped = 0
        for path in files:
            if self._privacy_filter is not None and self._privacy_filter.is_path_excluded(path):
                dropped += 1
                continue
            kept.append(self._scrubber.scrub(path))
        self._note_redaction(dropped)
        return tuple(kept)

    def _filter_clipboard(self, text: str) -> str:
        if not text:
            return ""
        if self._privacy_filter is not None and self._privacy_filter.is_clipboard_excluded(text):
            self._note_redaction(1)
            return ""
        scrubbed = self._scrubber.scrub(text)
        if self._max_clipboard_chars == 0:
            return ""
        return scrubbed[: self._max_clipboard_chars]

    def push(self, snapshot: WorkingSnapshot) -> WorkingSnapshot | None:
        """Filter, scrub, and append a snapshot; return None if dropped by privacy gate."""
        if self._privacy_filter is not None and self._privacy_filter.is_window_excluded(
            snapshot.active_app, snapshot.active_window
        ):
            self._note_redaction(1)
            return None
        clean = WorkingSnapshot(
            active_window=self._scrubber.scrub(snapshot.active_window),
            active_app=self._scrubber.scrub(snapshot.active_app),
            open_tabs=self._filter_tabs(snapshot.open_tabs),
            recent_files=self._filter_files(snapshot.recent_files),
            clipboard_preview=self._filter_clipboard(snapshot.clipboard_preview),
            ts=snapshot.ts,
            taint=snapshot.taint,
        )
        with self._lock:
            self._buffer.append(clean)
        return clean

    def latest(self) -> WorkingSnapshot | None:
        """Return the newest retained snapshot, or None when empty."""
        with self._lock:
            return self._buffer[-1] if self._buffer else None

    def snapshots(self, limit: int | None = None) -> tuple[WorkingSnapshot, ...]:
        """Return retained snapshots in chronological order (optionally last `limit`)."""
        with self._lock:
            items = tuple(self._buffer)
        if limit is None:
            return items
        if limit <= 0:
            return ()
        return items[-limit:]

    def clear(self) -> None:
        """Drop all buffered snapshots."""
        with self._lock:
            self._buffer.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._buffer)
