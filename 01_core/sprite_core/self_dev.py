from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sprite_core.policy import redact_secrets

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_ALLOWED_EXTS = frozenset({".py", ".ts", ".tsx", ".css", ".html", ".json", ".toml", ".yaml", ".yml", ".md"})
_SKIP_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__", "dist", "build", "target", "13_vendor_reference", "12_legacy_projects", "data"})
_PROTECTED_REL = frozenset(
    {
        "01_core/sprite_core/policy.py",
        "01_core/sprite_core/vault.py",
        "01_core/sprite_core/self_dev.py",
        "01_core/sprite_core/self_heal.py",
        "08_sandbox_and_exec/skill_forge/pipeline.py",
        "pyproject.toml",
    }
)
_PROTECTED_PREFIXES = ("data/vault", ".env", "13_vendor_reference/", "12_legacy_projects/", ".venv/", ".git/")
_MAX_FILE_BYTES = 160_000
_MAX_DIFF_CHARS = 8000
_JSON_OBJ_RE = re.compile(r"\{", re.DOTALL)

SELF_DEV_SYSTEM_PROMPT = """You are Sprite's Self-Dev code editing engine.
Given a user goal and the exact current content of ONE file, produce ONE minimal, surgical exact-match replacement as STRICT JSON ONLY:
{"summary": "short description", "target": "exact existing text from the file", "replacement": "new replacement text"}
Rules:
- `target` MUST appear verbatim inside the provided file (exact whitespace and newlines).
- `replacement` MUST contain the complete updated text (never leave it empty unless the user explicitly asks to delete code).
- Never add `shell=True`, `eval`, `exec`, hardcoded API keys, or unrelated changes.
- Output ONLY the raw JSON object, no markdown fences or explanation."""


def _norm_rel(path_str: str) -> str:
    return path_str.replace("\\", "/").lstrip("/")


class SelfDevAgent:
    """Safe, HITL-gated self-editing agent: inspect -> draft diff -> approve -> backup -> verify -> auto-rollback."""

    def __init__(self, project_root: Path, backup_root: Path) -> None:
        self.project_root = project_root.resolve()
        self.backup_root = backup_root
        self.history_path = backup_root / "history.json"
        self.pending_drafts: dict[str, dict[str, Any]] = {}

    def _validate_target(self, rel_path: str) -> tuple[Path, str]:
        norm = _norm_rel(rel_path)
        if not norm or ".." in norm.split("/"):
            raise ValueError("Invalid relative file path")
        low = norm.lower()
        if low in {p.lower() for p in _PROTECTED_REL} or any(low.startswith(pref) for pref in _PROTECTED_PREFIXES):
            raise ValueError(f"Protected security path cannot be self-edited: {norm}")
        full = (self.project_root / norm).resolve()
        if not full.is_relative_to(self.project_root):
            raise ValueError("Path escapes project root")
        if full.suffix.lower() not in _ALLOWED_EXTS:
            raise ValueError(f"Unsupported file extension for self-edit: {full.suffix}")
        return full, norm

    def list_editable_files(self, query: str = "", limit: int = 80) -> list[str]:
        low_q = query.strip().lower()
        out: list[str] = []
        for root, dirs, files in os.walk(self.project_root):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
            for fname in sorted(files):
                fpath = Path(root) / fname
                if fpath.suffix.lower() not in _ALLOWED_EXTS:
                    continue
                rel = str(fpath.relative_to(self.project_root)).replace("\\", "/")
                if rel.lower() in {p.lower() for p in _PROTECTED_REL}:
                    continue
                if low_q and low_q not in rel.lower():
                    continue
                out.append(rel)
                if len(out) >= limit:
                    return out
        return out

    def read_project_file(self, rel_path: str, *, max_chars: int = 16000) -> dict[str, Any]:
        full, norm = self._validate_target(rel_path)
        if not full.is_file():
            return {"ok": False, "error": f"file_not_found:{norm}"}
        if full.stat().st_size > _MAX_FILE_BYTES:
            return {"ok": False, "error": f"file_too_large:{norm}"}
        raw = full.read_text(encoding="utf-8", errors="ignore")
        return {"ok": True, "path": norm, "content": redact_secrets(raw[:max_chars]), "total_chars": len(raw)}

    def search_project_code(self, query: str, *, max_hits: int = 12) -> dict[str, Any]:
        terms = [t for t in re.findall(r"[a-z0-9_]+", query.lower()) if len(t) >= 2]
        if not terms:
            return {"ok": False, "error": "empty_query"}
        hits: list[dict[str, Any]] = []
        for rel in self.list_editable_files(limit=250):
            fpath = self.project_root / rel
            if not fpath.is_file() or fpath.stat().st_size > _MAX_FILE_BYTES:
                continue
            text = fpath.read_text(encoding="utf-8", errors="ignore")
            low = text.lower()
            score = sum(low.count(t) for t in terms)
            if score <= 0:
                continue
            idx = min((low.find(t) for t in terms if t in low), default=0)
            snippet = redact_secrets(" ".join(text[max(0, idx - 50) : idx + 150].split()))
            hits.append({"file": rel, "score": score, "snippet": snippet})
        hits.sort(key=lambda h: int(h["score"]), reverse=True)
        return {"ok": True, "query": query, "hits": hits[:max_hits]}

    def stage_patch(
        self,
        rel_path: str,
        target: str,
        replacement: str,
        summary: str = "",
        *,
        allow_delete: bool = False,
    ) -> dict[str, Any]:
        """Validate a surgical exact-match patch and return a preview unified diff without touching disk."""
        full, norm = self._validate_target(rel_path)
        if not full.is_file():
            return {"ok": False, "error": f"file_not_found:{norm}"}
        if not target:
            return {"ok": False, "error": "empty_target"}
        if not replacement and not allow_delete:
            return {"ok": False, "error": "blocked_empty_replacement_from_model"}
        if "shell=True" in replacement or "shell: true" in replacement:
            return {"ok": False, "error": "blocked_unsafe_pattern:shell=True"}
        if redact_secrets(replacement) != replacement:
            return {"ok": False, "error": "blocked_secret_in_patch"}
        original = full.read_text(encoding="utf-8")
        occurrences = original.count(target)
        if occurrences != 1:
            return {
                "ok": False,
                "error": (
                    f"target_must_match_exactly_once:found_{occurrences} — "
                    f"'{norm}' does not contain that exact snippet. Pick the matching file and enter a concrete edit goal "
                    "(e.g. 'add a button to toggle OpenCV gestures')."
                ),
            }
        updated = original.replace(target, replacement, 1)
        diff = "".join(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                updated.splitlines(keepends=True),
                fromfile=f"a/{norm}",
                tofile=f"b/{norm}",
            )
        )
        draft_id = f"sd-{uuid.uuid4().hex[:8]}"
        digest = hashlib.sha256(f"{norm}\n{target}\n{replacement}".encode()).hexdigest()
        draft = {
            "draft_id": draft_id,
            "path": norm,
            "target": target,
            "replacement": replacement,
            "summary": (summary.strip() or f"Edit {norm}")[:160],
            "diff": redact_secrets(diff[:_MAX_DIFF_CHARS]),
            "sha256": digest,
            "created_at": datetime.now(UTC).isoformat(),
        }
        self.pending_drafts[draft_id] = draft
        return {"ok": True, "draft": draft}

    async def draft_patch_with_model(
        self,
        rel_path: str,
        goal: str,
        adapter: Any,
        *,
        model_kwargs: dict[str, Any] | None = None,
        fallback_adapter: Any | None = None,
        fallback_kwargs: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Ask the active LLM to inspect the file and produce a strict JSON surgical patch."""
        ctx_val = int((model_kwargs or {}).get("num_ctx", 4096))
        char_cap = 16000 if ctx_val >= 8192 else 10000
        loaded = self.read_project_file(rel_path, max_chars=char_cap)
        if not loaded.get("ok"):
            return loaded
        truncated_note = "\n[Note: file truncated to fit model context; edit only text shown above.]" if int(loaded.get("total_chars", 0)) > char_cap else ""
        messages = [
            {"role": "system", "content": SELF_DEV_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Goal: {goal.strip()}\n\nFile: {loaded['path']}{truncated_note}\n```\n{loaded['content']}\n```",
            },
        ]
        try:
            raw = str(await adapter.generate(messages, **(model_kwargs or {})))
        except Exception as exc:
            if fallback_adapter is None:
                return {"ok": False, "error": f"model_error:{redact_secrets(str(exc)[:260])}"}
            try:
                raw = str(await fallback_adapter.generate(messages, **(fallback_kwargs or {})))
            except Exception as fb_exc:
                return {"ok": False, "error": f"model_error:{redact_secrets(str(fb_exc)[:260])}"}
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)
        match = _JSON_OBJ_RE.search(cleaned)
        if not match:
            return {"ok": False, "error": "model_did_not_return_json_patch", "raw_preview": redact_secrets(raw[:400])}
        try:
            parsed, _ = json.JSONDecoder().raw_decode(cleaned, match.start())
        except json.JSONDecodeError as exc:
            return {"ok": False, "error": f"invalid_json_patch:{exc.msg}", "raw_preview": redact_secrets(raw[:300])}
        if not isinstance(parsed, dict):
            return {"ok": False, "error": "patch_json_not_object"}
        allow_del = any(w in goal.lower() for w in ("delete", "remove", "drop", "strip"))
        return self.stage_patch(
            rel_path,
            str(parsed.get("target", "")),
            str(parsed.get("replacement", "")),
            summary=str(parsed.get("summary", goal)),
            allow_delete=allow_del,
        )

    def _run_cmd(self, argv: list[str], cwd: Path, timeout_s: float = 90.0) -> dict[str, Any]:
        proc = subprocess.run(  # noqa: S603
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        tail = (proc.stdout + "\n" + proc.stderr).strip()[-1200:]
        return {
            "cmd": " ".join(Path(argv[0]).name if i == 0 else a for i, a in enumerate(argv)),
            "ok": proc.returncode == 0,
            "rc": proc.returncode,
            "output": redact_secrets(tail),
        }

    def verify_path(self, norm_path: str) -> dict[str, Any]:
        """Run targeted static checks + build for the edited file (argv only, zero shell=True)."""
        checks: list[dict[str, Any]] = []
        full = self.project_root / norm_path
        scripts_dir = self.project_root / ".venv" / ("Scripts" if os.name == "nt" else "bin")
        if full.suffix.lower() == ".py":
            ruff_p = scripts_dir / ("ruff.exe" if os.name == "nt" else "ruff")
            mypy_p = scripts_dir / ("mypy.exe" if os.name == "nt" else "mypy")
            py_p = scripts_dir / ("python.exe" if os.name == "nt" else "python")
            ruff_bin = str(ruff_p) if ruff_p.is_file() else shutil.which("ruff")
            mypy_bin = str(mypy_p) if mypy_p.is_file() else shutil.which("mypy")
            py_bin = str(py_p) if py_p.is_file() else shutil.which("python")
            if ruff_bin:
                checks.append(self._run_cmd([ruff_bin, "check", norm_path], self.project_root, timeout_s=30.0))
            if mypy_bin:
                checks.append(self._run_cmd([mypy_bin, norm_path], self.project_root, timeout_s=45.0))
            if py_bin and (not checks or all(c["ok"] for c in checks)):
                checks.append(self._run_cmd([py_bin, "-m", "py_compile", norm_path], self.project_root, timeout_s=15.0))
        elif norm_path.startswith("10_ui_hud/"):
            npm_bin = shutil.which("npm.cmd") or shutil.which("npm")
            if npm_bin:
                hud_dir = self.project_root / "10_ui_hud"
                checks.append(self._run_cmd([npm_bin, "run", "typecheck"], hud_dir, timeout_s=45.0))
                if checks[-1]["ok"]:
                    checks.append(self._run_cmd([npm_bin, "run", "build"], hud_dir, timeout_s=60.0))
        ok = all(c["ok"] for c in checks) if checks else True
        return {"ok": ok, "checks": checks}

    def _load_history(self) -> list[dict[str, Any]]:
        if not self.history_path.is_file():
            return []
        try:
            data = json.loads(self.history_path.read_text(encoding="utf-8"))
            return list(data) if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save_history(self, items: list[dict[str, Any]]) -> None:
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        self.history_path.write_text(json.dumps(items[:40], indent=2), encoding="utf-8")

    def list_history(self) -> list[dict[str, Any]]:
        return self._load_history()

    def apply_draft(self, draft_id: str, *, run_verify: bool = True) -> dict[str, Any]:
        """Backup target file, apply draft, run verification, and auto-rollback if checks fail."""
        draft = self.pending_drafts.get(draft_id)
        if draft is None:
            return {"ok": False, "error": f"draft_not_found:{draft_id}"}
        norm = str(draft["path"])
        full, _ = self._validate_target(norm)
        original = full.read_text(encoding="utf-8")
        if original.count(str(draft["target"])) != 1:
            return {"ok": False, "error": "file_changed_since_draft"}

        bdir = self.backup_root / draft_id
        bdir.mkdir(parents=True, exist_ok=True)
        backup_file = bdir / "original.bak"
        backup_file.write_text(original, encoding="utf-8")

        updated = original.replace(str(draft["target"]), str(draft["replacement"]), 1)
        full.write_text(updated, encoding="utf-8")

        verify_res = self.verify_path(norm) if run_verify else {"ok": True, "checks": []}
        rolled_back = False
        status = "applied_verified"
        if not verify_res["ok"]:
            full.write_text(original, encoding="utf-8")
            rolled_back = True
            status = "auto_rolled_back"

        record = {
            "draft_id": draft_id,
            "path": norm,
            "summary": draft["summary"],
            "status": status,
            "backup_file": str(backup_file),
            "checks": verify_res["checks"],
            "applied_at": datetime.now(UTC).isoformat(),
            "rolled_back": rolled_back,
        }
        hist = self._load_history()
        hist.insert(0, record)
        self._save_history(hist)
        self.pending_drafts.pop(draft_id, None)
        return {"ok": verify_res["ok"], "rolled_back": rolled_back, "record": record, "verify": verify_res}

    def rollback_edit(self, draft_id: str | None = None) -> dict[str, Any]:
        """Restore the specified (or latest applied) edit from its backup snapshot."""
        hist = self._load_history()
        target_rec = next(
            (r for r in hist if (draft_id is None or r.get("draft_id") == draft_id) and not r.get("rolled_back")),
            None,
        )
        if target_rec is None:
            return {"ok": False, "error": "no_reversible_edit_found"}
        backup_file = Path(str(target_rec.get("backup_file", "")))
        norm = str(target_rec.get("path", ""))
        if not backup_file.is_file():
            return {"ok": False, "error": "backup_snapshot_missing"}
        full, _ = self._validate_target(norm)
        full.write_text(backup_file.read_text(encoding="utf-8"), encoding="utf-8")
        target_rec["rolled_back"] = True
        target_rec["status"] = "rolled_back"
        self._save_history(hist)
        return {"ok": True, "restored": norm, "draft_id": target_rec["draft_id"]}
