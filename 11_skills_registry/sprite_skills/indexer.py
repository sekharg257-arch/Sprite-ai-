from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def parse_skill_frontmatter(content: str, fallback_name: str) -> tuple[str, str]:
    match = _FRONTMATTER_RE.match(content)
    if not match:
        first_line = next(
            (ln.strip("# ").strip() for ln in content.splitlines() if ln.strip()), fallback_name
        )
        return fallback_name, first_line[:160]
    name = fallback_name
    desc = ""
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        val = v.strip().strip('"').strip("'")
        if key == "name" and val:
            name = val
        elif key == "description" and val:
            desc = val[:160]
    return name, desc or fallback_name


def _load_manifest(custom_dir: Path) -> dict[str, str]:
    manifest = custom_dir / "manifest.json"
    if not manifest.is_file():
        return {}
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def index_skills(
    registry_root: Path,
    conn: sqlite3.Connection,
    *,
    domains: tuple[str, ...] = (
        "engineering",
        "science",
        "security",
        "design_ui",
        "diagrams",
        "desktop_control",
        "browser_automation",
        "memory_rag",
        "voice_realtime",
        "sandbox_exec",
        "orchestration",
        "ingested",
        "custom_signed",
    ),
) -> dict[str, Any]:
    """Index SKILL.md files into skill_index + skill_fts; refuse unsigned custom_signed/ entries."""
    indexed = 0
    rejected: list[str] = []
    manifest = _load_manifest(registry_root / "custom_signed")

    for domain in domains:
        dom_dir = registry_root / domain
        if not dom_dir.is_dir():
            continue
        for md_path in sorted(dom_dir.rglob("SKILL.md")):
            raw = md_path.read_text(encoding="utf-8", errors="ignore")
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            rel_name = md_path.parent.name
            if domain == "custom_signed":
                expected = manifest.get(rel_name) or manifest.get(md_path.name)
                if not expected or expected != digest:
                    rejected.append(str(md_path))
                    continue
                trust = "custom_signed"
            else:
                trust = "bundled"
            name, desc = parse_skill_frontmatter(raw, rel_name)
            skill_id = hashlib.sha256(f"{domain}:{rel_name}:{md_path}".encode()).hexdigest()[:16]
            conn.execute("DELETE FROM skill_index WHERE skill_id = ?", (skill_id,))
            conn.execute(
                """
                INSERT INTO skill_index (skill_id, name, domain, trigger_summary, path, sha256, trust_level, token_estimate)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (skill_id, name, domain, desc, str(md_path), digest, trust, estimate_tokens(raw)),
            )
            indexed += 1
    conn.commit()
    return {"indexed": indexed, "rejected_unsigned": rejected}
