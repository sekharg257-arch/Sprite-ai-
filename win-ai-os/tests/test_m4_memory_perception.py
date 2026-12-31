"""Milestone 4 tests for memory stores and fail-closed perception pipeline."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from common.config import load_configs
from common.schemas import TaintLevel
from common.vault import SecretScrubber
from memory.episodic_store import EpisodicStore
from memory.hybrid_rag import (
    DEFAULT_RRF_K,
    HashedBoWEmbedder,
    HybridRagStore,
    TokenOverlapReranker,
)
from memory.temporal_kg import TemporalKnowledgeGraph
from memory.working_context import WorkingContextBuffer, WorkingSnapshot
from perception.pipeline import (
    MockDxgiFrameSource,
    MockEtwSource,
    MockFileWatcherSource,
    MockSileroVadSource,
    MockWinEventSource,
    PerceptionEvent,
    PerceptionEventKind,
    PerceptionPipeline,
    PrivacyFilter,
)

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def _load_privacy_filter() -> PrivacyFilter:
    configs = load_configs(CONFIG_DIR)
    return PrivacyFilter(configs.privacy)


def _assert_sqlite_wal_full(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        sync = conn.execute("PRAGMA synchronous;").fetchone()[0]
    finally:
        conn.close()
    assert str(mode).lower() == "wal"
    # SQLite synchronous=FULL corresponds to integer value 2.
    assert int(sync) == 2


def test_working_context_bounded_and_scrubbed() -> None:
    scrubber = SecretScrubber()
    canary_literal = "canary-value-9876"
    scrubber.register(canary_literal)
    fake_api_key = "sk-proj-" + "AbCdEfGhIjKlMnOpQrStUv12"

    buf = WorkingContextBuffer(max_snapshots=3, scrubber=scrubber, max_clipboard_chars=60)
    base_ts = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    for idx in range(5):
        snap = WorkingSnapshot(
            active_window=f"editor-{idx} {canary_literal}",
            active_app="Code.exe",
            open_tabs=(f"https://docs.python.org/{idx}",),
            recent_files=(rf"C:\proj\file_{idx}.py",),
            clipboard_preview=f"token={fake_api_key} note={idx}",
            ts=base_ts + timedelta(seconds=idx),
            taint=TaintLevel.UNTRUSTED_FILE,
        )
        stored = buf.push(snap)
        assert stored is not None

    assert len(buf) == 3
    items = buf.snapshots()
    assert [item.recent_files[0] for item in items] == [
        r"C:\proj\file_2.py",
        r"C:\proj\file_3.py",
        r"C:\proj\file_4.py",
    ]
    latest = buf.latest()
    assert latest is not None
    assert canary_literal not in latest.active_window
    assert "[REDACTED]" in latest.active_window
    assert fake_api_key not in latest.clipboard_preview
    assert latest.taint == TaintLevel.UNTRUSTED_FILE


def test_working_context_privacy_filter_drops_excluded_fields() -> None:
    pf = _load_privacy_filter()
    buf = WorkingContextBuffer(max_snapshots=5, privacy_filter=pf)

    blocked = buf.push(
        WorkingSnapshot(
            active_window="Vault",
            active_app="1Password.exe",
            open_tabs=("https://docs.python.org/3/",),
        )
    )
    assert blocked is None
    assert len(buf) == 0

    kept = buf.push(
        WorkingSnapshot(
            active_window="main.py - VSCode",
            active_app="Code.exe",
            open_tabs=("https://docs.python.org/3/", "https://secure.chase.com/dashboard"),
            recent_files=(r"C:\repo\main.py", r"C:\repo\.env", r"C:\vault\secret.dpapi"),
            clipboard_preview="sk-proj-" + "XyZ0123456789abcdefghijklm",
        )
    )
    assert kept is not None
    assert kept.open_tabs == ("https://docs.python.org/3/",)
    assert kept.recent_files == (r"C:\repo\main.py",)
    assert kept.clipboard_preview == ""
    assert pf.redacted_count >= 5


def _seed_episodes(store: EpisodicStore, canary_val: str) -> None:
    store.record(
        run_id="run-1",
        actor="planner",
        action="deploy",
        outcome="success",
        summary=f"Deployed staging build using {canary_val}",
        tags=("staging", "deploy"),
        taint=TaintLevel.INTERNAL_MEMORY,
        created_at="2026-01-10T10:00:00Z",
    )
    store.record(
        run_id="run-2",
        actor="worker",
        action="deploy",
        outcome="failure",
        summary="Production deploy rollback triggered by latency spike",
        tags=("prod", "rollback"),
        taint=TaintLevel.UNTRUSTED_FILE,
        created_at="2026-02-15T10:00:00Z",
    )
    store.record(
        run_id="run-3",
        actor="researcher",
        action="read_docs",
        outcome="success",
        summary="Reviewed SQLite WAL indexing notes",
        tags=("docs",),
        taint=TaintLevel.UNTRUSTED_WEB,
        created_at="2026-03-20T10:00:00Z",
    )


def test_episodic_store_fts5_date_window_and_redaction(tmp_path: Path) -> None:
    db_path = tmp_path / "episodic.db"
    scrubber = SecretScrubber()
    canary_val = "omega-canary-entry-42"
    scrubber.register(canary_val)

    with EpisodicStore(db_path, scrubber=scrubber) as store:
        _seed_episodes(store, canary_val)
        jan_hits = store.search(
            "deploy",
            since_iso="2026-01-01T00:00:00Z",
            until_iso="2026-01-31T23:59:59Z",
        )
        assert len(jan_hits) == 1
        assert jan_hits[0].run_id == "run-1"
        assert canary_val not in jan_hits[0].summary
        assert "[REDACTED]" in jan_hits[0].summary
        assert jan_hits[0].score is not None and jan_hits[0].score > 0.0

        window_only = store.search(
            "",
            since_iso="2026-02-01T00:00:00Z",
            until_iso="2026-03-01T00:00:00Z",
        )
        assert [item.run_id for item in window_only] == ["run-2"]
        assert [item.run_id for item in store.recent(limit=2)] == ["run-3", "run-2"]
        assert store.search("deploy: (staging)??")

    _assert_sqlite_wal_full(db_path)


def test_temporal_kg_bitemporal_queries_and_invalidation(tmp_path: Path) -> None:
    db_path = tmp_path / "kg.db"
    api_token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    t1, t2, t3 = "2026-01-01T00:00:00Z", "2026-06-01T00:00:00Z", "2026-09-01T00:00:00Z"

    with TemporalKnowledgeGraph(db_path) as kg:
        f1 = kg.assert_fact(
            "alice", "works_at", "Acme",
            valid_from=t1, recorded_at=t1, source_taint=TaintLevel.INTERNAL_MEMORY,
        )
        f2 = kg.assert_fact(
            "alice", "works_at", f"Globex {api_token}",
            valid_from=t2, recorded_at=t2, source_taint=TaintLevel.UNTRUSTED_FILE,
        )
        old_belief = kg.query_as_of("alice", "works_at", valid_at=t2, recorded_at=t1)
        assert [f.object for f in old_belief] == ["Acme"]
        past_view = kg.query_as_of("alice", "works_at", valid_at=t1, recorded_at=t2)
        assert [f.object for f in past_view] == ["Acme"]
        assert past_view[0].valid_to == "2026-06-01T00:00:00+00:00"

        curr_view = kg.query_as_of("alice", "works_at", valid_at=t2, recorded_at=t2)
        assert len(curr_view) == 1
        assert api_token not in curr_view[0].object and "[REDACTED]" in curr_view[0].object
        assert curr_view[0].source_taint == TaintLevel.UNTRUSTED_FILE

        kg.invalidate_fact(f2.fact_id, valid_to=t3, recorded_at=t3)
        assert kg.query_as_of("alice", "works_at", valid_at=t3, recorded_at=t3) == []
        assert len(kg.query_as_of("alice", "works_at", valid_at=t3, recorded_at=t2)) == 1
        assert f1.fact_id in {row.fact_id for row in kg.history("alice", "works_at")}
        assert len(kg.history("alice", "works_at")) >= 4

    _assert_sqlite_wal_full(db_path)


def test_temporal_kg_commitments(tmp_path: Path) -> None:
    t1, t2, t3 = "2026-01-01T00:00:00Z", "2026-06-01T00:00:00Z", "2026-09-01T00:00:00Z"
    with TemporalKnowledgeGraph(tmp_path / "commitments.db") as kg:
        c1 = kg.assert_fact(
            "alice", "commitment", "Send Q3 roadmap",
            valid_from=t1, valid_to=t3, recorded_at=t1,
        )
        kg.assert_fact(
            "task-9", "description", "Ship privacy audit",
            valid_from=t2, recorded_at=t2, entity_type="commitment",
        )
        active_feb = kg.commitments(active_at="2026-02-01T00:00:00Z", recorded_at=t2)
        assert [fact.fact_id for fact in active_feb] == [c1.fact_id]
        active_jul = kg.commitments(active_at="2026-07-01T00:00:00Z", recorded_at=t2)
        assert {fact.subject for fact in active_jul} == {"alice", "task-9"}


def _seed_rag_chunks(store: HybridRagStore, synthetic_aws_id: str) -> None:
    store.add_chunk(
        doc_id="doc-trusted",
        text="SQLite WAL synchronous FULL configuration guide",
        source="internal://handbook",
        taint=TaintLevel.INTERNAL_MEMORY,
        chunk_id="c-trusted",
    )
    store.add_chunk(
        doc_id="doc-web",
        text=f"SQLite WAL durability notes and leaked key {synthetic_aws_id}",
        source="https://example.org/sqlite",
        taint=TaintLevel.UNTRUSTED_WEB,
        chunk_id="c-web",
    )
    store.add_chunk(
        doc_id="doc-comms",
        text="Unrelated email about weekend hiking trip",
        source="mail://inbox",
        taint=TaintLevel.UNTRUSTED_COMMS,
        chunk_id="c-comms",
    )


def test_hybrid_rag_rrf_k60_reranker_and_taint_propagation(tmp_path: Path) -> None:
    embedder = HashedBoWEmbedder(dim=128)
    vec_a = embedder.embed("windows dpapi secret vault")
    assert len(vec_a) == 128 and vec_a == embedder.embed("windows dpapi secret vault")

    db_path = tmp_path / "rag.db"
    synthetic_aws_id = "AKIA" + "1234567890ABCDEF"
    with HybridRagStore(
        db_path, embedder=embedder, reranker=TokenOverlapReranker(), rrf_k=DEFAULT_RRF_K
    ) as store:
        _seed_rag_chunks(store, synthetic_aws_id)
        hits = store.search("SQLite WAL durability", limit=3, use_reranker=False)
        top = hits[0]
        assert top.chunk.chunk_id == "c-web"
        assert top.taint == TaintLevel.UNTRUSTED_WEB and top.taint == top.chunk.taint
        assert synthetic_aws_id not in top.chunk.text and "[REDACTED]" in top.chunk.text

        expected_rrf = (
            (1.0 / (60 + top.bm25_rank) if top.bm25_rank is not None else 0.0)
            + (1.0 / (60 + top.vector_rank) if top.vector_rank is not None else 0.0)
        )
        assert top.rrf_score == pytest.approx(expected_rrf)
        reranked = store.search("SQLite WAL durability", limit=2, use_reranker=True)
        assert reranked[0].rerank_score is not None and reranked[0].rerank_score > 0.0
        trusted_only = store.search(
            "SQLite WAL durability", limit=5, max_taint=TaintLevel.INTERNAL_MEMORY
        )
        assert [hit.chunk.chunk_id for hit in trusted_only] == ["c-trusted"]
        assert store.delete_chunk("c-comms") is True and store.count() == 2

    _assert_sqlite_wal_full(db_path)


def _emit_allowed_events(
    win_src: MockWinEventSource,
    file_src: MockFileWatcherSource,
    etw_src: MockEtwSource,
    dxgi_src: MockDxgiFrameSource,
    vad_src: MockSileroVadSource,
) -> None:
    win_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.WINDOW_EVENT, source="win-event",
        app="Code.exe", window_title="app.py - hidden-project-codename",
        summary="Switched to editor", taint=TaintLevel.TRUSTED_OWNER,
    ))
    file_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.FILE_CHANGE, source="file-watcher",
        path=r"C:\workspace\src\app.py", summary="Modified app.py",
        taint=TaintLevel.UNTRUSTED_FILE,
    ))
    etw_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.ETW_EVENT, source="etw",
        app="python.exe", summary="Started test runner",
        taint=TaintLevel.INTERNAL_MEMORY,
    ))
    dxgi_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.DXGI_FRAME, source="dxgi",
        app="msedge.exe", window_title="Python Documentation",
        url="https://docs.python.org/3/", summary="OCR diff summary",
        taint=TaintLevel.UNTRUSTED_WEB,
    ))
    vad_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.VAD_SPEECH, source="silero-vad",
        summary="Speech segment detected", taint=TaintLevel.TRUSTED_OWNER,
    ))


def _emit_excluded_events(
    win_src: MockWinEventSource,
    file_src: MockFileWatcherSource,
    dxgi_src: MockDxgiFrameSource,
) -> None:
    win_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.WINDOW_EVENT, source="win-event",
        app="1Password.exe", window_title="Personal Vault", summary="pw-secret-marker",
    ))
    win_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.WINDOW_EVENT, source="win-event",
        app="msedge.exe", window_title="New Tab - InPrivate", summary="private-window-marker",
    ))
    dxgi_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.DXGI_FRAME, source="dxgi",
        app="msedge.exe", window_title="Account Overview",
        url="https://secure.chase.com/dashboard", summary="banking-domain-marker",
    ))
    file_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.FILE_CHANGE, source="file-watcher",
        path=r"C:\workspace\.env", summary="dotenv-marker",
    ))
    file_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.FILE_CHANGE, source="file-watcher",
        path=r"C:\secrets\vault_key.dpapi", summary="dpapi-marker",
    ))
    win_src.emit(PerceptionEvent(
        kind=PerceptionEventKind.WINDOW_EVENT, source="win-event",
        app="", window_title="Unknown surface", summary="unknown-app-marker",
    ))


def _assert_no_excluded_content(episodes: EpisodicStore, working: WorkingContextBuffer) -> None:
    blob = " ".join(
        f"{ep.actor} {ep.action} {ep.summary} {' '.join(ep.tags)}" for ep in episodes.recent(20)
    )
    for forbidden in (
        "pw-secret-marker", "private-window-marker", "banking-domain-marker",
        "dotenv-marker", "dpapi-marker", "unknown-app-marker",
        "1Password", "chase.com", ".env", ".dpapi", "hidden-project-codename",
    ):
        assert forbidden not in blob

    snap_blob = " ".join(
        f"{s.active_app} {s.active_window} {' '.join(s.open_tabs)} {' '.join(s.recent_files)}"
        for s in working.snapshots()
    )
    for forbidden in ("1Password", "InPrivate", "chase.com", ".env", ".dpapi"):
        assert forbidden not in snap_blob
    assert "hidden-project-codename" not in snap_blob
    assert "[REDACTED]" in snap_blob


def test_perception_pipeline_strict_privacy_exclusions(tmp_path: Path) -> None:
    pf = _load_privacy_filter()
    scrubber = SecretScrubber()
    scrubber.register("hidden-project-codename")
    working = WorkingContextBuffer(max_snapshots=10, scrubber=scrubber, privacy_filter=pf)
    episodes = EpisodicStore(tmp_path / "perception.db", scrubber=scrubber)
    file_src = MockFileWatcherSource("file-watcher")
    win_src = MockWinEventSource("win-event")
    etw_src = MockEtwSource("etw")
    dxgi_src = MockDxgiFrameSource("dxgi")
    vad_src = MockSileroVadSource("silero-vad")
    pipeline = PerceptionPipeline(
        sources=(win_src, file_src, etw_src, dxgi_src, vad_src),
        privacy_filter=pf,
        working_context=working,
        episodic_store=episodes,
        scrubber=scrubber,
    )
    try:
        _emit_allowed_events(win_src, file_src, etw_src, dxgi_src, vad_src)
        _emit_excluded_events(win_src, file_src, dxgi_src)
        accepted = pipeline.poll_once()
        assert len(accepted) == 5
        stats = pipeline.stats()
        assert (stats.ingested, stats.dropped_privacy, pipeline.redacted_count) == (5, 6, 6)
        assert (stats.emitted_episodes, stats.emitted_snapshots) == (5, 5)
        _assert_no_excluded_content(episodes, working)
    finally:
        episodes.close()
