from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


class ProgressiveSkillLoader:
    """Enforces Tier-0 compact index <= 2k tokens & max 5 active SKILL.md (<= 6k tokens)."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        max_index_tokens: int = 2000,
        max_active_skills: int = 5,
        max_active_tokens: int = 6000,
    ) -> None:
        self.conn = conn
        self.max_index_tokens = max_index_tokens
        self.max_active_skills = max_active_skills
        self.max_active_tokens = max_active_tokens

    def total_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) FROM skill_index").fetchone()
        return int(row[0]) if row else 0

    def tier0_index(self) -> list[dict[str, str]]:
        rows = self.conn.execute(
            "SELECT skill_id, name, domain, trigger_summary FROM skill_index ORDER BY domain, name"
        ).fetchall()
        out: list[dict[str, str]] = []
        used = 0
        for r in rows:
            entry = {"skill_id": str(r[0]), "name": str(r[1]), "domain": str(r[2]), "trigger": str(r[3])}
            cost = max(1, (len(entry["name"]) + len(entry["trigger"]) + 8) // 4)
            if used + cost > self.max_index_tokens:
                break
            out.append(entry)
            used += cost
        return out

    def all_skills(self) -> list[dict[str, str]]:
        """Return every indexed skill/repo without token truncation."""
        rows = self.conn.execute(
            "SELECT skill_id, name, domain, trigger_summary FROM skill_index ORDER BY domain, name"
        ).fetchall()
        return [
            {"skill_id": str(r[0]), "name": str(r[1]), "domain": str(r[2]), "trigger": str(r[3])}
            for r in rows
        ]

    def compact_catalog(self, max_chars: int = 2400) -> tuple[str, int]:
        """Build a dense 1-line-per-skill catalog covering every indexed repo inside max_chars."""
        skills = self.all_skills()
        if not skills:
            return "- (none indexed)", 0
        budget = max(200, max_chars)
        # Reserve ~4 chars per line overhead ("- " + ": " + "\n") plus name length
        names_only = ", ".join(s["name"] for s in skills)
        if len(names_only) > budget:
            return names_only[: max(0, budget - 3)] + "...", len(skills)
        overhead = sum(len(s["name"]) + 5 for s in skills)
        desc_each = (budget - overhead) // len(skills)
        if desc_each < 12:
            return names_only, len(skills)
        desc_cap = min(desc_each, 72)
        lines: list[str] = []
        for s in skills:
            trig = " ".join(s["trigger"].split())
            short = trig[:desc_cap].rstrip(" ,;:-") if trig else s["domain"]
            lines.append(f"- {s['name']}: {short}")
        return "\n".join(lines), len(skills)

    def load_by_names(
        self,
        names: list[str],
        *,
        limit: int = 16,
        max_chars_each: int = 500,
        max_total_chars: int = 3600,
    ) -> list[dict[str, Any]]:
        """Load SKILL.md excerpts for explicit pinned/fallback repo or skill names."""
        wanted = [n.strip().lower() for n in names if n.strip()]
        if not wanted or limit <= 0 or max_total_chars <= 0:
            return []
        placeholders = ",".join("?" for _ in wanted)
        rows = self.conn.execute(
            f"""
            SELECT skill_id, name, domain, path, token_estimate, trust_level
            FROM skill_index
            WHERE lower(name) IN ({placeholders})
            ORDER BY name
            """,  # noqa: S608
            wanted,
        ).fetchall()
        loaded: list[dict[str, Any]] = []
        used_chars = 0
        for r in rows:
            if len(loaded) >= limit:
                break
            p = Path(str(r[3]))
            if not p.is_file():
                continue
            raw = p.read_text(encoding="utf-8", errors="ignore")
            snippet = raw[:max_chars_each]
            if used_chars + len(snippet) > max_total_chars and loaded:
                break
            loaded.append(
                {
                    "skill_id": str(r[0]),
                    "name": str(r[1]),
                    "domain": str(r[2]),
                    "trust_level": str(r[5]),
                    "tokens": max(1, len(snippet) // 4),
                    "content": snippet,
                }
            )
            used_chars += len(snippet)
        return loaded

    def load_matching(
        self,
        query: str,
        *,
        limit: int | None = None,
        max_tokens: int | None = None,
    ) -> list[dict[str, Any]]:
        tokens = _TOKEN_RE.findall(query.lower())
        if not tokens:
            return []
        active_cap = self.max_active_skills if limit is None else max(1, limit)
        token_cap = self.max_active_tokens if max_tokens is None else max(100, max_tokens)
        fts_q = " OR ".join(f'"{t}"' for t in tokens[:10])
        rows = self.conn.execute(
            """
            SELECT s.skill_id, s.name, s.domain, s.path, s.token_estimate, s.trust_level
            FROM skill_fts ft
            JOIN skill_index s ON s.rowid = ft.rowid
            WHERE skill_fts MATCH ?
            ORDER BY bm25(skill_fts)
            LIMIT ?
            """,
            (fts_q, active_cap * 2),
        ).fetchall()
        loaded: list[dict[str, Any]] = []
        used_tokens = 0
        for r in rows:
            if len(loaded) >= active_cap:
                break
            p = Path(str(r[3]))
            if not p.is_file():
                continue
            content = p.read_text(encoding="utf-8", errors="ignore")
            cost = max(1, len(content) // 4)
            if used_tokens + cost > token_cap:
                continue
            loaded.append(
                {
                    "skill_id": str(r[0]),
                    "name": str(r[1]),
                    "domain": str(r[2]),
                    "trust_level": str(r[5]),
                    "tokens": cost,
                    "content": content,
                }
            )
            used_tokens += cost
        return loaded
