from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

from .backend import ultron_argv
from .config import OPENJARVIS_HOME, SpriteConfig


def _run(cfg: SpriteConfig, repo: Path | None, args: list[str],
         timeout: float = 600.0) -> subprocess.CompletedProcess[str]:
    argv = [*ultron_argv(cfg, repo), "memory", *args]
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=timeout,
        encoding="utf-8", errors="replace",
    )


def index_path(cfg: SpriteConfig, repo: Path | None, path: str | Path,
               chunk_size: int | None = None,
               chunk_overlap: int | None = None) -> subprocess.CompletedProcess[str]:
    args = ["index", str(path)]
    if chunk_size:
        args += ["--chunk-size", str(chunk_size)]
    if chunk_overlap:
        args += ["--chunk-overlap", str(chunk_overlap)]
    return _run(cfg, repo, args)


def search(cfg: SpriteConfig, repo: Path | None, query: str,
           k: int | None = None) -> subprocess.CompletedProcess[str]:
    args = ["search"]
    if k:
        args += ["-k", str(k)]
    args.append(query)
    return _run(cfg, repo, args)


def default_db_path() -> Path:
    path = OPENJARVIS_HOME / "memory.db"
    config = OPENJARVIS_HOME / "config.toml"
    if config.exists():
        try:
            data = tomllib.loads(config.read_text(encoding="utf-8"))
            db = (
                data.get("tools", {}).get("storage", {}).get("db_path")
                if isinstance(data, dict) else None
            )
            if db:
                path = Path(db).expanduser()
        except (OSError, tomllib.TOMLDecodeError):
            pass
    return path


def status() -> None:
    path = default_db_path()
    print("backend: sqlite (FTS5, zero dependencies)")
    print(f"db_path: {path}")
    if path.exists():
        print(f"size: {path.stat().st_size:,} bytes")
    else:
        print("size: (not created yet — run `sprite memory index <path>`)")
    print("optional: faiss / colbert / bm25 / hybrid via OpenUltron extras")
