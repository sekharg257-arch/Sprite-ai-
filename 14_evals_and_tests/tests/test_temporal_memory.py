from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sprite_memory.store import ThreeTierMemory
from sprite_memory.temporal import parse_time_window


def test_parse_time_window_supported_phrases() -> None:
    ref = datetime(2026, 12, 30, 15, 30, tzinfo=UTC)  # Wednesday

    s, u, label = parse_time_window("what did I do today?", now=ref)
    assert (s, u, label) == (
        "2026-12-30T00:00:00+00:00",
        "2026-12-31T00:00:00+00:00",
        "today",
    )

    s, u, label = parse_time_window("yesterday notes", now=ref)
    assert (s, u, label) == (
        "2026-12-29T00:00:00+00:00",
        "2026-12-30T00:00:00+00:00",
        "yesterday",
    )

    s, u, label = parse_time_window("this week summary", now=ref)
    assert (s, u, label) == (
        "2026-12-28T00:00:00+00:00",
        "2027-01-04T00:00:00+00:00",
        "this week",
    )

    s, u, label = parse_time_window("what did I decide last week?", now=ref)
    assert (s, u, label) == (
        "2026-12-21T00:00:00+00:00",
        "2026-12-28T00:00:00+00:00",
        "last week",
    )

    s, u, label = parse_time_window("past 5 days", now=ref)
    assert label == "past 5 days"
    assert s == "2026-12-25T15:30:00+00:00"
    assert u == "2026-12-31T00:00:00+00:00"

    s, u, label = parse_time_window("this month", now=ref)
    assert (s, u, label) == (
        "2026-12-01T00:00:00+00:00",
        "2027-01-01T00:00:00+00:00",
        "this month",
    )

    s, u, label = parse_time_window("last month", now=ref)
    assert (s, u, label) == (
        "2026-11-01T00:00:00+00:00",
        "2026-12-01T00:00:00+00:00",
        "last month",
    )

    s, u, label = parse_time_window("on monday", now=ref)
    assert (s, u, label) == (
        "2026-12-28T00:00:00+00:00",
        "2026-12-29T00:00:00+00:00",
        "on monday",
    )

    s, u, label = parse_time_window("on friday", now=ref)
    assert (s, u, label) == (
        "2026-12-25T00:00:00+00:00",
        "2026-12-26T00:00:00+00:00",
        "on friday",
    )

    assert parse_time_window("no temporal hint here", now=ref) == (None, None, "")
    assert parse_time_window("   ", now=ref) == (None, None, "")

    naive_ref = datetime(2026, 12, 30, 10, 0)
    assert parse_time_window("today", now=naive_ref)[2] == "today"


def test_decisions_episodes_fts_redaction_and_timeline(tmp_path: Path) -> None:
    mem = ThreeTierMemory(tmp_path / "temporal.db")
    try:
        fake_secret = "sk-" + "TemporalSecretValue99999"
        old_ts = "2026-12-22T12:00:00+00:00"
        recent_ts = datetime.now(UTC).isoformat()

        d_old = mem.record_decision(
            "owner",
            "database choice",
            f"Keep SQLite WAL with {fake_secret}",
            rationale="Single laptop reliability",
            tags="arch,db",
            created_at=old_ts,
        )
        assert fake_secret not in d_old["decision"]
        assert "[REDACTED]" in d_old["decision"]

        mem.record_decision(
            "owner",
            "cloud fallback",
            "Use Cloudflare Workers AI",
            rationale="10k free neurons/day",
            tags="cloud,ai",
            created_at=recent_ts,
        )

        # FTS search + date window filtering
        ref = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
        since_lw, until_lw, _ = parse_time_window("last week", now=ref)
        lw_hits = mem.search_decisions("SQLite", since_iso=since_lw, until_iso=until_lw)
        assert len(lw_hits) == 1 and lw_hits[0]["topic"] == "database choice"
        assert mem.search_decisions("Cloudflare", since_iso=since_lw, until_iso=until_lw) == []
        assert len(mem.search_decisions("")) == 2

        ep = mem.record_episode(
            "owner",
            "guard",
            f"Verified safety locks leaked {fake_secret}",
            tags="audit",
            created_at=recent_ts,
        )
        assert fake_secret not in ep["summary"] and "[REDACTED]" in ep["summary"]
        assert len(mem.search_episodes("safety")) == 1
        assert len(mem.search_episodes("")) == 1

        mem.remember_fact("owner", "pref", "model", "qwen3.5:2b")
        tl = mem.timeline(days=7, user_id="owner", limit=10)
        kinds = {item["kind"] for item in tl}
        assert {"decision", "episode", "fact"}.issubset(kinds)
        assert all(fake_secret not in str(item) for item in tl)
    finally:
        mem.close()
