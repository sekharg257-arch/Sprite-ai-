from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sprite_core.policy import redact_secrets
from sprite_skills.indexer import index_skills

_GITHUB_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_COPYLEFT_HINTS = ("agpl", "gnu affero", "elastic license", "gpl-3", "gplv3", "gnu general public license")
_MIN_FREE_DISK_GB = 5.0
_GIT_LOCK = threading.Lock()


def parse_github_url(url: str) -> tuple[str, str, str]:
    """Validate strictly https://github.com/<owner>/<repo>[.git] to prevent command/SSRF injection."""
    cleaned = url.strip()
    match = _GITHUB_URL_RE.match(cleaned)
    if not match:
        raise ValueError("Only clean https://github.com/<owner>/<repo> URLs are allowed")
    owner, repo = match.group(1), match.group(2)
    if ".." in owner or ".." in repo:
        raise ValueError("Invalid repository path segment")
    return owner, repo, f"https://github.com/{owner}/{repo}.git"


def detect_license_warning(repo_dir: Path) -> tuple[str, bool]:
    for cand in ("LICENSE", "LICENSE.txt", "LICENSE.md", "COPYING"):
        p = repo_dir / cand
        if p.is_file():
            head = p.read_text(encoding="utf-8", errors="ignore")[:600].lower()
            if any(h in head for h in _COPYLEFT_HINTS):
                return head.splitlines()[0][:64] if head.splitlines() else "copyleft", True
            if "apache" in head:
                return "Apache-2.0", False
            if "mit license" in head or "permission is hereby granted" in head:
                return "MIT", False
            return cand, False
    return "unknown", False


def _detect_stack(repo_dir: Path) -> list[str]:
    tags: list[str] = []
    if (repo_dir / "Cargo.toml").is_file():
        tags.append("Rust")
    if (repo_dir / "pyproject.toml").is_file() or (repo_dir / "requirements.txt").is_file():
        tags.append("Python")
    if (repo_dir / "package.json").is_file():
        tags.append("Node/TypeScript")
    if (repo_dir / "Dockerfile").is_file():
        tags.append("Docker")
    return tags or ["Docs/Reference"]


def _git_run(git_bin: str, args: list[str], *, cwd: Path | None = None, timeout_s: float = 120.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [git_bin, *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
        creationflags=_CREATE_NO_WINDOW,
    )


def _extract_readme_summary(repo_dir: Path, max_chars: int = 900) -> tuple[str, str]:
    """Read real README.md text (stripped of badges/HTML/secrets) so FTS5 retrieves by capability."""
    for name in ("README.md", "readme.md", "README.rst", "README.txt", "README"):
        p = repo_dir / name
        if not p.is_file():
            continue
        raw = p.read_text(encoding="utf-8", errors="ignore")[:8000]
        raw = re.sub(r"<!--.*?-->", " ", raw, flags=re.DOTALL)
        raw = re.sub(r"<[^>]+>", " ", raw)
        raw = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", raw)
        raw = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", raw)
        raw = re.sub(r"```.*?```", " ", raw, flags=re.DOTALL)
        lines = [ln.strip(" #>*|-") for ln in raw.splitlines()]
        clean_lines = [ln for ln in lines if len(ln) > 12 and not ln.lower().startswith("http")]
        joined = redact_secrets(" ".join(clean_lines))
        joined = re.sub(r"\s+", " ", joined).strip()
        return joined[:150], joined[:max_chars]
    return "", ""


class RepoUpdater:
    """Unlimited deduplicated GitHub repo indexer (50-200+ repos via lazy SQLite FTS5, zero RAM bloat)."""

    def __init__(self, vendor_root: Path, skills_root: Path, manifest_path: Path) -> None:
        self.vendor_root = vendor_root
        self.skills_root = skills_root
        self.manifest_path = manifest_path

    def list_ingested(self) -> list[dict[str, Any]]:
        if not self.manifest_path.is_file():
            return []
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            return list(data) if isinstance(data, list) else []
        except json.JSONDecodeError:
            return []

    def _save_manifest(self, items: list[dict[str, Any]]) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(items, indent=2), encoding="utf-8")

    def _repo_key(self, owner: str, repo: str) -> str:
        return f"{owner.strip().lower()}/{repo.strip().lower()}"

    def _write_skill_pointer(
        self,
        owner: str,
        repo: str,
        url: str,
        sha: str,
        lic: str,
        copyleft: bool,
        stack: list[str],
        repo_dir: Path | None = None,
    ) -> Path:
        skill_dir = self.skills_root / "ingested" / repo.lower()
        skill_dir.mkdir(parents=True, exist_ok=True)
        caution = " (isolated reference/sidecar — copyleft/custom license)" if copyleft else ""
        short_desc, body_excerpt = _extract_readme_summary(repo_dir) if (repo_dir and repo_dir.is_dir()) else ("", "")
        desc = f"{short_desc} ({', '.join(stack)}, {lic})" if short_desc else f"Reference skill from {owner}/{repo} ({', '.join(stack)}, {lic})"
        desc = desc.replace("\n", " ").replace(":", " -")[:160]
        readme_block = f"\n## Capabilities Summary\n{body_excerpt}\n" if body_excerpt else ""
        md = (
            "---\n"
            f"name: {repo.lower()}\n"
            f"description: {desc}\n"
            "---\n"
            f"# {owner}/{repo}\n\n"
            f"- Source: `{url}`\n"
            f"- Local path: `13_vendor_reference/{repo}`\n"
            f"- Commit: `{sha}` | License: `{lic}`{caution}\n"
            f"- Stack: {', '.join(stack)}\n"
            f"{readme_block}\n"
            "Quarantined reference pointer: retrieved lazily via FTS5 so 60+ repos consume <5 MB RAM; never hot-load untrusted code in-process.\n"
        )
        path = skill_dir / "SKILL.md"
        path.write_text(md, encoding="utf-8")
        return path

    def _build_entry(self, owner: str, repo: str, clone_url: str, dest: Path, action: str, git_bin: str) -> dict[str, Any]:
        sha_proc = _git_run(git_bin, ["-C", str(dest), "rev-parse", "--short", "HEAD"], timeout_s=10.0)
        sha = sha_proc.stdout.strip() or "unknown"
        lic, copyleft = detect_license_warning(dest)
        stack = _detect_stack(dest)
        skill_path = self._write_skill_pointer(owner, repo, clone_url, sha, lic, copyleft, stack, repo_dir=dest)
        return {
            "owner": owner,
            "repo": repo,
            "repo_key": self._repo_key(owner, repo),
            "url": clone_url,
            "sha": sha,
            "action": action,
            "license": lic,
            "copyleft_warning": copyleft,
            "stack": stack,
            "skill_path": str(skill_path),
            "updated_at": datetime.now(UTC).isoformat(),
        }

    def ingest_or_update(self, github_url: str, conn: sqlite3.Connection, *, force_pull: bool = False) -> dict[str, Any]:
        owner, repo, clone_url = parse_github_url(github_url)
        key = self._repo_key(owner, repo)
        existing_list = self.list_ingested()
        existing_match = next(
            (i for i in existing_list if str(i.get("repo_key", "")).lower() == key or str(i.get("repo", "")).lower() == repo.lower()),
            None,
        )
        dest = self.vendor_root / repo

        # Strict dedupe: never re-clone the same GitHub repo when already indexed and not forced
        if existing_match is not None and dest.is_dir() and not force_pull:
            return {"ok": True, "action": "already_indexed", "duplicate_skipped": True, "repo": existing_match}

        git_bin = shutil.which("git")
        if git_bin is None:
            return {"ok": False, "error": "git_not_installed"}

        with _GIT_LOCK:
            self.vendor_root.mkdir(parents=True, exist_ok=True)
            if (dest / ".git").is_dir():
                proc = _git_run(git_bin, ["-C", str(dest), "pull", "--ff-only"])
                action = "updated"
            else:
                free_gb = shutil.disk_usage(self.vendor_root).free / (1024**3)
                if free_gb < _MIN_FREE_DISK_GB:
                    return {"ok": False, "error": f"low_disk_space:{free_gb:.1f}GB_free"}
                proc = _git_run(git_bin, ["clone", "--depth", "1", "--single-branch", clone_url, str(dest)])
                action = "cloned"

            if proc.returncode != 0:
                return {"ok": False, "action": action, "error": redact_secrets(proc.stderr[:400] or proc.stdout[:400])}

            entry = self._build_entry(owner, repo, clone_url, dest, action, git_bin)
            idx = index_skills(self.skills_root, conn)

        updated = [item for item in existing_list if str(item.get("repo", "")).lower() != repo.lower()]
        updated.insert(0, entry)
        self._save_manifest(updated)
        return {"ok": True, "duplicate_skipped": False, "repo": entry, "skills_indexed": idx["indexed"]}

    def sync_vendor_dir(self, conn: sqlite3.Connection) -> dict[str, Any]:
        """Register every existing folder in 13_vendor_reference/ without re-cloning duplicates."""
        git_bin = shutil.which("git")
        if git_bin is None or not self.vendor_root.is_dir():
            return {"ok": False, "error": "git_or_vendor_dir_missing", "synced": 0}

        with _GIT_LOCK:
            existing_map = {str(i.get("repo", "")).lower(): i for i in self.list_ingested()}
            added = 0
            for child in sorted(self.vendor_root.iterdir()):
                if not child.is_dir() or not (child / ".git").is_dir():
                    continue
                if child.name.lower() in existing_map:
                    continue
                rem = _git_run(git_bin, ["-C", str(child), "remote", "get-url", "origin"], timeout_s=10.0)
                raw_url = rem.stdout.strip()
                try:
                    owner, remote_repo, clone_url = parse_github_url(raw_url)
                except ValueError:
                    owner, remote_repo, clone_url = "local", child.name, raw_url or f"local://{child.name}"
                repo_label = child.name if remote_repo.lower() != child.name.lower() else remote_repo
                existing_map[child.name.lower()] = self._build_entry(owner, repo_label, clone_url, child, "synced_existing", git_bin)
                added += 1
            items = sorted(existing_map.values(), key=lambda x: str(x.get("repo", "")).lower())
            self._save_manifest(items)
            idx = index_skills(self.skills_root, conn)
        return {"ok": True, "synced_new": added, "total_repos": len(items), "skills_indexed": idx["indexed"]}

    def refresh_all_skill_pointers(self, conn: sqlite3.Connection) -> dict[str, Any]:
        """Rebuild SKILL.md pointers from real local README.md files (offline, zero cloning)."""
        items = self.list_ingested()
        refreshed = 0
        for item in items:
            repo = str(item.get("repo", ""))
            dest = self.vendor_root / repo
            if not repo or not dest.is_dir():
                continue
            self._write_skill_pointer(
                str(item.get("owner", "local")),
                repo,
                str(item.get("url", "")),
                str(item.get("sha", "unknown")),
                str(item.get("license", "unknown")),
                bool(item.get("copyleft_warning", False)),
                list(item.get("stack", ["Docs/Reference"])),
                repo_dir=dest,
            )
            refreshed += 1
        idx = index_skills(self.skills_root, conn)
        return {"ok": True, "refreshed": refreshed, "skills_indexed": idx["indexed"]}

    def update_all(self, conn: sqlite3.Connection) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        for item in self.list_ingested():
            url = str(item.get("url", ""))
            if url.startswith("https://github.com/"):
                results.append(self.ingest_or_update(url, conn, force_pull=True))
        ok_count = sum(1 for r in results if r.get("ok"))
        return {"ok": True, "total": len(results), "updated": ok_count, "results": results}
