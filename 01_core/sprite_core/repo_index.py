from __future__ import annotations

import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from sprite_core.policy import redact_secrets

_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target", ".next"})
_INDEX_EXTS = frozenset({".md", ".rst", ".txt", ".py", ".rs", ".ts", ".tsx", ".js", ".jsx", ".yaml", ".yml", ".toml"})
_MAX_FILES_PER_REPO = 200
_MAX_FILE_BYTES = 4_000_000
_CHUNK_CHARS = 1200
_MAX_CHUNKS_PER_FILE = 12
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{2,}")


def _priority_key(rel_path: str) -> tuple[int, int, str]:
    low = rel_path.lower()
    name = Path(low).name
    if name.startswith("readme"):
        return (0, len(low), low)
    if name.endswith("skill.md") or "architecture" in name or "agents" in name:
        return (1, len(low), low)
    if low.endswith(".md"):
        return (2, len(low), low)
    return (3, len(low), low)


def _chunk_text(text: str, *, chunk_chars: int = _CHUNK_CHARS, max_chunks: int = _MAX_CHUNKS_PER_FILE) -> list[str]:
    cleaned = redact_secrets(text)
    chunks: list[str] = []
    pos = 0
    total = len(cleaned)
    while pos < total and len(chunks) < max_chunks:
        piece = cleaned[pos : pos + chunk_chars].strip()
        if len(piece) >= 24:
            chunks.append(piece)
        pos += chunk_chars
    return chunks


def _fts_query(raw: str) -> str:
    terms = list(dict.fromkeys(t.lower() for t in _TOKEN_RE.findall(raw)))[:8]
    return " OR ".join(f'"{t}"' for t in terms)


class RepoKnowledgeIndex:
    """Pre-indexed SQLite FTS5 chunk store covering all cloned repos for millisecond retrieval."""

    def __init__(self, vendor_root: Path, db_path: Path) -> None:
        self.vendor_root = vendor_root
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    repo TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    chunk_idx INTEGER NOT NULL,
                    content TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_repo ON chunks(repo);
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    repo, rel_path, content,
                    content='chunks', content_rowid='id',
                    tokenize='porter unicode61'
                );
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            chunk_count = int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
            repo_count = int(conn.execute("SELECT COUNT(DISTINCT repo) FROM chunks").fetchone()[0])
            row = conn.execute("SELECT value FROM meta WHERE key = 'built_at'").fetchone()
        return {
            "ok": True,
            "db_path": str(self.db_path),
            "repos_indexed": repo_count,
            "chunks_indexed": chunk_count,
            "built_at": row[0] if row else None,
        }

    def build(self, *, disabled_repos: set[str] | None = None) -> dict[str, Any]:
        """Rebuild the FTS5 chunk index from all vendored repos in one fast transaction."""
        if not self.vendor_root.is_dir():
            return {"ok": False, "error": "vendor_root_missing", "repos_indexed": 0, "chunks_indexed": 0}
        t0 = time.perf_counter()
        skip = {r.lower() for r in (disabled_repos or set())}
        rows: list[tuple[str, str, int, str]] = []
        repos_indexed = 0

        for child in sorted(self.vendor_root.iterdir()):
            if not child.is_dir() or child.name.lower() in skip:
                continue
            candidates: list[tuple[Path, str]] = []
            for root, dirs, files in os.walk(child):
                dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
                for fname in files:
                    fpath = Path(root) / fname
                    if fpath.suffix.lower() not in _INDEX_EXTS:
                        continue
                    try:
                        if fpath.stat().st_size > _MAX_FILE_BYTES:
                            continue
                        rel = str(fpath.relative_to(child)).replace("\\", "/")
                    except (OSError, ValueError):
                        continue
                    candidates.append((fpath, rel))
            candidates.sort(key=lambda pair: _priority_key(pair[1]))
            added_any = False
            for fpath, rel in candidates[:_MAX_FILES_PER_REPO]:
                try:
                    raw = fpath.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for idx, chunk in enumerate(_chunk_text(raw)):
                    rows.append((child.name, rel, idx, chunk))
                    added_any = True
            if added_any:
                repos_indexed += 1

        now_ts = str(int(time.time()))
        with self._connect() as conn:
            conn.execute("DELETE FROM chunks")
            conn.executemany(
                "INSERT INTO chunks (repo, rel_path, chunk_idx, content) VALUES (?, ?, ?, ?)",
                rows,
            )
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('built_at', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (now_ts,),
            )
            conn.commit()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": True,
            "repos_indexed": repos_indexed,
            "chunks_indexed": len(rows),
            "elapsed_ms": elapsed_ms,
        }

    def search(self, query: str, *, repo: str | None = None, limit: int = 10) -> dict[str, Any]:
        """Instant BM25 FTS5 retrieval across one repo or all indexed repos."""
        t0 = time.perf_counter()
        fts_q = _fts_query(query)
        if not fts_q:
            return {"ok": False, "error": "empty_search_query", "hits": [], "elapsed_ms": 0.0}
        lim = max(1, min(40, int(limit)))
        with self._connect() as conn:
            try:
                if repo:
                    cur = conn.execute(
                        """
                        SELECT c.repo, c.rel_path, c.content, bm25(chunks_fts) AS rank
                        FROM chunks_fts
                        JOIN chunks c ON c.id = chunks_fts.rowid
                        WHERE chunks_fts MATCH ? AND lower(c.repo) = lower(?)
                        ORDER BY rank LIMIT ?
                        """,
                        (fts_q, repo.strip(), lim),
                    )
                else:
                    cur = conn.execute(
                        """
                        SELECT c.repo, c.rel_path, c.content, bm25(chunks_fts) AS rank
                        FROM chunks_fts
                        JOIN chunks c ON c.id = chunks_fts.rowid
                        WHERE chunks_fts MATCH ?
                        ORDER BY rank LIMIT ?
                        """,
                        (fts_q, lim),
                    )
                found = cur.fetchall()
            except sqlite3.OperationalError:
                like = f"%{query.strip()}%"
                if repo:
                    found = conn.execute(
                        "SELECT repo, rel_path, content, 0.0 FROM chunks WHERE lower(repo) = lower(?) AND content LIKE ? LIMIT ?",
                        (repo.strip(), like, lim),
                    ).fetchall()
                else:
                    found = conn.execute(
                        "SELECT repo, rel_path, content, 0.0 FROM chunks WHERE content LIKE ? LIMIT ?",
                        (like, lim),
                    ).fetchall()
        hits = [
            {
                "repo": str(r[0]),
                "file": str(r[1]),
                "snippet": redact_secrets(" ".join(str(r[2]).split())[:260]),
                "rank": round(float(r[3]), 4),
            }
            for r in found
        ]
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {"ok": True, "query": query, "hits": hits, "elapsed_ms": elapsed_ms, "source": "fts5"}
