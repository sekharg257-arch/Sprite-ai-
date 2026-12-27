from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
import traceback
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from sprite_core.policy import redact_secrets
from sprite_core.vision_eyes import see_and_describe

_LOG = logging.getLogger(__name__)
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_HEX_RE = re.compile(r"0x[0-9a-fA-F]+")
_NUM_RE = re.compile(r"\b\d{3,}\b")
_STOP_WORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "not", "was", "are", "but",
        "error", "exception", "failed", "none", "true", "false", "object", "line", "file", "module",
        "traceback", "most", "recent", "call", "last", "self", "async", "await", "return",
    }
)
_HEAL_PRIORITY_REPOS = (
    "hermes-agent-self-evolution",
    "superpowers",
    "claude-code-best-practice",
    "OpenHands",
    "OpenJarvis",
    "hermes-official-plugins",
    "public-apis",
    "public-api-lists",
    "API-mega-list",
)
_OLLAMA_LOCAL_TAGS = "http://127.0.0.1:11434/api/tags"
_DEFAULT_OLLAMA_PATHS = (
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
)
_MAX_LOG_ENTRIES = 50


def normalize_error_signature(exc_type: str, rel_file: str, line_no: int, message: str) -> str:
    """Create a stable SHA-256 fingerprint across repeated identical errors."""
    norm_msg = _HEX_RE.sub("0xADDR", redact_secrets(message.lower()))
    norm_msg = _NUM_RE.sub("NUM", norm_msg)[:160].strip()
    raw = f"{exc_type}|{rel_file}|{line_no}|{norm_msg}"
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]


def extract_error_location(exc: BaseException, project_root: Path) -> tuple[str, int]:
    """Return `(relative_path, line_no)` for the deepest traceback frame inside `project_root`."""
    root = project_root.resolve()
    found_rel = ""
    found_line = 0
    for frame in traceback.extract_tb(exc.__traceback__):
        try:
            fpath = Path(frame.filename).resolve()
            if fpath.is_relative_to(root):
                rel = str(fpath.relative_to(root)).replace("\\", "/")
                if not rel.startswith((".venv/", "13_vendor_reference/", "12_legacy_projects/")):
                    found_rel = rel
                    found_line = int(frame.lineno or 0)
        except (OSError, ValueError):
            continue
    return found_rel, found_line


def _extract_search_terms(exc_type: str, message: str, rel_file: str) -> str:
    raw = f"{exc_type} {message} {Path(rel_file).stem if rel_file else ''}"
    tokens = [t for t in re.findall(r"[a-zA-Z0-9_]{3,}", raw.lower()) if t not in _STOP_WORDS]
    deduped = list(dict.fromkeys(tokens))
    return " ".join(deduped[:5]) or "retry error handling"


def _find_ollama_binary() -> str | None:
    which = shutil.which("ollama")
    if which:
        return which
    for cand in _DEFAULT_OLLAMA_PATHS:
        if cand.is_file():
            return str(cand)
    return None


class SelfHealEngine:
    """Bounded ECC-style self-healing engine: Tier-A silent runtime recovery + Tier-B repo/vision patch healing.

    Invariants:
    - Zero `shell=True`, zero unsigned in-process hot-loading, zero mutations of protected security files.
    - Strict circuit breaker (`max_attempts_per_hour`, `cooldown_s`) prevents infinite retry/churn loops.
    - Tier-A runtime healers (Ollama GPU-0 restart, DB dir/FTS re-index, camera lock reset) run silently by default.
    - Tier-B patches ground across all 73 cloned GitHub repos + optional screen vision, back up, verify via
      ruff/mypy/py_compile (+ npm typecheck/build), and auto-rollback on any check failure.
    """

    def __init__(
        self,
        project_root: Path,
        data_dir: Path,
        *,
        self_dev: Any | None = None,
        engines: Any | None = None,
        skill_loader: Any | None = None,
        vault: Any | None = None,
        gestures: Any | None = None,
        memory: Any | None = None,
        skills_dir: Path | None = None,
        repo_index: Any | None = None,
    ) -> None:
        self.project_root = project_root.resolve()
        self.data_dir = data_dir
        self.config_path = data_dir / "self_heal_config.json"
        self.log_path = data_dir / "self_heal_log.json"
        self.reload_flag_path = data_dir / "reload_requested.json"
        self.self_dev = self_dev
        self.engines = engines
        self.skill_loader = skill_loader
        self.vault = vault
        self.gestures = gestures
        self.memory = memory
        self.skills_dir = skills_dir or (self.project_root / "11_skills_registry")
        self.repo_index = repo_index

        self.auto_runtime_heal: bool = True
        self.auto_apply_code_patches: bool = False
        self.vision_diagnostics: bool = True
        self.max_attempts_per_hour: int = 2
        self.cooldown_s: float = 45.0
        self._attempts: dict[str, deque[float]] = {}
        self._last_ollama_restart: float = 0.0
        self._load_config()

    def _load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(data, dict):
            return
        if isinstance(data.get("auto_runtime_heal"), bool):
            self.auto_runtime_heal = data["auto_runtime_heal"]
        if isinstance(data.get("auto_apply_code_patches"), bool):
            self.auto_apply_code_patches = data["auto_apply_code_patches"]
        if isinstance(data.get("vision_diagnostics"), bool):
            self.vision_diagnostics = data["vision_diagnostics"]
        if isinstance(data.get("max_attempts_per_hour"), int):
            self.max_attempts_per_hour = max(1, min(10, data["max_attempts_per_hour"]))

    def _save_config(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "auto_runtime_heal": self.auto_runtime_heal,
            "auto_apply_code_patches": self.auto_apply_code_patches,
            "vision_diagnostics": self.vision_diagnostics,
            "max_attempts_per_hour": self.max_attempts_per_hour,
            "cooldown_s": self.cooldown_s,
        }
        self.config_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def configure(
        self,
        *,
        auto_runtime_heal: bool | None = None,
        auto_apply_code_patches: bool | None = None,
        vision_diagnostics: bool | None = None,
        max_attempts_per_hour: int | None = None,
    ) -> dict[str, Any]:
        if auto_runtime_heal is not None:
            self.auto_runtime_heal = bool(auto_runtime_heal)
        if auto_apply_code_patches is not None:
            self.auto_apply_code_patches = bool(auto_apply_code_patches)
        if vision_diagnostics is not None:
            self.vision_diagnostics = bool(vision_diagnostics)
        if max_attempts_per_hour is not None:
            self.max_attempts_per_hour = max(1, min(10, int(max_attempts_per_hour)))
        self._save_config()
        return self.status()

    def _load_log(self) -> list[dict[str, Any]]:
        if not self.log_path.is_file():
            return []
        try:
            raw = json.loads(self.log_path.read_text(encoding="utf-8"))
            return list(raw) if isinstance(raw, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _append_log(self, entry: dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        items = self._load_log()
        safe = {**entry, "ts": datetime.now(UTC).isoformat()}
        items.insert(0, safe)
        self.log_path.write_text(json.dumps(items[:_MAX_LOG_ENTRIES], indent=2), encoding="utf-8")

    def history(self, limit: int = 20) -> list[dict[str, Any]]:
        return self._load_log()[: max(1, min(_MAX_LOG_ENTRIES, limit))]

    def status(self) -> dict[str, Any]:
        recent = self.history(limit=10)
        now = time.monotonic()
        active_breakers = sum(
            1
            for q in self._attempts.values()
            if len([t for t in q if now - t < 3600.0]) >= self.max_attempts_per_hour
        )
        return {
            "ok": True,
            "auto_runtime_heal": self.auto_runtime_heal,
            "auto_apply_code_patches": self.auto_apply_code_patches,
            "vision_diagnostics": self.vision_diagnostics,
            "vision_ready": bool(self.vault is not None and self.vault.get_secret("GEMINI_API_KEY")),
            "max_attempts_per_hour": self.max_attempts_per_hour,
            "cooldown_s": self.cooldown_s,
            "active_circuit_breakers": active_breakers,
            "incidents_logged": len(self._load_log()),
            "recent": recent[:5],
        }

    def _check_breaker(self, sig: str, *, record: bool = True) -> bool:
        """Return True if healing is permitted under cooldown + rolling 1-hour attempt cap."""
        now = time.monotonic()
        bucket = self._attempts.setdefault(sig, deque())
        while bucket and now - bucket[0] >= 3600.0:
            bucket.popleft()
        if len(bucket) >= self.max_attempts_per_hour:
            return False
        if bucket and now - bucket[-1] < self.cooldown_s:
            return False
        if record:
            bucket.append(now)
        return True

    def _ollama_alive(self) -> bool:
        try:
            resp = httpx.get(_OLLAMA_LOCAL_TAGS, timeout=1.5)
            return resp.status_code == 200
        except Exception:
            return False

    async def _restart_ollama_gpu0(self) -> dict[str, Any]:
        if self._ollama_alive():
            return {"ok": True, "action": "ollama_already_up"}
        now = time.monotonic()
        if now - self._last_ollama_restart < 60.0:
            return {"ok": False, "action": "ollama_restart_cooldown"}
        ollama_bin = _find_ollama_binary()
        if not ollama_bin:
            return {"ok": False, "action": "ollama_binary_missing"}
        self._last_ollama_restart = now
        env = os.environ.copy()
        env["CUDA_VISIBLE_DEVICES"] = "0"
        env["OLLAMA_MAX_LOADED_MODELS"] = "1"
        env["OLLAMA_NUM_PARALLEL"] = "1"
        env["OLLAMA_KEEP_ALIVE"] = "2m"
        try:
            subprocess.Popen(  # noqa: S603
                [ollama_bin, "serve"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
            )
        except Exception as exc:
            return {"ok": False, "action": "ollama_spawn_failed", "error": redact_secrets(str(exc))}
        for _ in range(16):
            await asyncio.sleep(0.4)
            if self._ollama_alive():
                return {"ok": True, "action": "ollama_restarted_gpu0"}
        return {"ok": False, "action": "ollama_restart_timeout"}

    async def recover_runtime(self, exc: BaseException | str, *, context: str = "brain") -> dict[str, Any]:
        """Tier-A silent runtime healer: recovers Ollama, SQLite dir/skills, camera lock, or transient errors."""
        if not self.auto_runtime_heal:
            return {"recovered": False, "retry_recommended": False, "actions": ["runtime_heal_disabled"]}
        msg = redact_secrets(str(exc))
        low = msg.lower()
        actions: list[str] = []
        recovered = False
        retry_recommended = False

        is_http_400 = "400" in low or "context length" in low or "longer than the context" in low
        if is_http_400:
            actions.append("prompt_compaction_recommended")
            retry_recommended = True
        elif any(k in low for k in ("11434", "connection refused", "all connection attempts failed", "connecterror", "unreachable")):
            res = await self._restart_ollama_gpu0()
            actions.append(str(res.get("action")))
            if res.get("ok"):
                recovered = True
                retry_recommended = True

        if any(k in low for k in ("no such file", "database is locked", "no such table", "skill_index")):
            self.data_dir.mkdir(parents=True, exist_ok=True)
            if self.memory is not None and self.skills_dir.is_dir():
                try:
                    from sprite_skills.indexer import index_skills

                    index_skills(self.skills_dir, self.memory.conn)
                    actions.append("reindexed_skills_fts5")
                    recovered = True
                    retry_recommended = True
                except Exception:
                    actions.append("reindex_failed")

        if self.gestures is not None and any(k in low for k in ("camera", "cv2", "videocapture", "frame_read")):
            try:
                self.gestures.stop()
                actions.append("released_camera_lock")
                recovered = True
            except Exception:
                actions.append("camera_release_failed")

        if any(k in low for k in ("429", "rate limit", "timed out", "timeout", "temporarily unavailable")):
            actions.append("transient_backoff_retry")
            retry_recommended = True

        self._append_log(
            {
                "tier": "A_runtime",
                "context": context,
                "error": msg[:260],
                "recovered": recovered,
                "actions": actions,
            }
        )
        return {"recovered": recovered, "retry_recommended": retry_recommended, "actions": actions}

    def request_supervised_reload(self, reason: str, path: str = "") -> None:
        """Signal the Rust supervisor (sprite-rs supervise) to restart the Python worker cleanly."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {"reason": redact_secrets(reason)[:200], "path": path, "ts": datetime.now(UTC).isoformat()}
        self.reload_flag_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def consume_reload_request(self) -> dict[str, Any] | None:
        if not self.reload_flag_path.is_file():
            return None
        try:
            data = json.loads(self.reload_flag_path.read_text(encoding="utf-8"))
            self.reload_flag_path.unlink(missing_ok=True)
            return dict(data) if isinstance(data, dict) else {"reason": "reload"}
        except (OSError, json.JSONDecodeError):
            return None

    def search_healing_references(self, exc_type: str, message: str, rel_file: str = "", *, max_repos: int = 8) -> dict[str, Any]:
        """Ground fixes across all cloned GitHub repos via FTS5 index first (fallback: disk scan)."""
        query = _extract_search_terms(exc_type, message, rel_file)
        hits: list[dict[str, Any]] = []
        repos_checked: list[str] = []

        if self.repo_index is not None:
            try:
                fts = self.repo_index.search(query, limit=10)
                if fts.get("ok") and fts.get("hits"):
                    for h in fts["hits"]:
                        rname = str(h.get("repo", ""))
                        if rname and rname not in repos_checked:
                            repos_checked.append(rname)
                        hits.append(
                            {
                                "repo": rname,
                                "file": str(h.get("file", "")),
                                "snippet": redact_secrets(str(h.get("snippet", ""))[:220]),
                            }
                        )
            except Exception as exc:
                _LOG.debug("self_heal FTS5 search failed: %s", exc)

        if not hits and self.engines is not None:
            candidates = list(_HEAL_PRIORITY_REPOS)
            try:
                all_engines = [str(e.get("repo", "")) for e in self.engines.list_engines() if e.get("enabled")]
                for name in all_engines:
                    if name and name.lower() not in {c.lower() for c in candidates}:
                        candidates.append(name)
            except Exception as exc:
                _LOG.debug("self_heal list_engines failed: %s", exc)
            for repo_name in candidates[: max_repos * 2]:
                if len(repos_checked) >= max_repos:
                    break
                try:
                    res = self.engines.search_repo_files(repo_name, query, max_hits=2)
                except Exception as exc:
                    _LOG.debug("self_heal repo search failed for %s: %s", repo_name, exc)
                    continue
                if not res.get("ok"):
                    continue
                repos_checked.append(repo_name)
                for h in res.get("hits", []):
                    hits.append(
                        {
                            "repo": repo_name,
                            "file": str(h.get("file", "")),
                            "snippet": redact_secrets(str(h.get("snippet", ""))[:220]),
                        }
                    )
                    if len(hits) >= 12:
                        break
                if len(hits) >= 12:
                    break

        skill_hits: list[str] = []
        if self.skill_loader is not None:
            try:
                loaded = self.skill_loader.search(query, limit=4) if hasattr(self.skill_loader, "search") else []
                for sk in loaded:
                    skill_hits.append(str(sk.get("name", "") if isinstance(sk, dict) else sk))
            except Exception as exc:
                _LOG.debug("self_heal skill search failed: %s", exc)

        return {"query": query, "repos_checked": repos_checked, "repo_hits": hits, "skills": skill_hits}

    async def diagnose_with_vision(self, question: str = "") -> dict[str, Any]:
        """Capture screen and diagnose visible UI errors, stack traces, or popups (graceful offline fallback)."""
        if not self.vision_diagnostics:
            return {"ok": False, "skipped": "vision_diagnostics_disabled"}
        api_key = self.vault.get_secret("GEMINI_API_KEY") if self.vault is not None else None
        if not api_key:
            return {"ok": False, "skipped": "gemini_key_missing"}
        prompt = question.strip() or (
            "Inspect this screen strictly for software errors, red toast banners, stack traces, HTTP codes, "
            "crashed panels, or blocked dialogs. State the exact error text and likely cause concisely."
        )
        try:
            res = await see_and_describe(
                "screen",
                question=prompt,
                api_key=api_key,
                save_dir=self.data_dir / "vision_heal",
                memory=self.memory,
                remember=False,
            )
        except Exception as exc:
            return {"ok": False, "error": redact_secrets(str(exc)[:240])}
        if res.get("description"):
            res["description"] = redact_secrets(str(res["description"]))
        return res

    def record_incident(self, exc: BaseException, *, context: str = "server") -> dict[str, Any]:
        """Record a redacted incident synchronously (used by FastAPI global exception handler)."""
        rel, line_no = extract_error_location(exc, self.project_root)
        exc_type = type(exc).__name__
        msg = redact_secrets(str(exc)[:300])
        sig = normalize_error_signature(exc_type, rel, line_no, msg)
        entry = {
            "tier": "incident",
            "sig": sig,
            "context": context,
            "exc_type": exc_type,
            "file": rel,
            "line": line_no,
            "error": msg,
        }
        self._append_log(entry)
        return entry

    async def diagnose_and_stage_fix(
        self,
        exc: BaseException,
        *,
        adapter: Any | None = None,
        model_kwargs: dict[str, Any] | None = None,
        context: str = "brain",
        use_vision: bool = True,
    ) -> dict[str, Any]:
        """Tier-B bounded self-heal: fingerprint -> circuit breaker -> repos + vision -> surgical patch -> verify/rollback."""
        rel, line_no = extract_error_location(exc, self.project_root)
        exc_type = type(exc).__name__
        msg = redact_secrets(str(exc)[:320])
        sig = normalize_error_signature(exc_type, rel, line_no, msg)

        if not self._check_breaker(sig, record=True):
            return {"ok": False, "sig": sig, "status": "circuit_breaker_open", "file": rel, "line": line_no}

        refs = self.search_healing_references(exc_type, msg, rel)
        vision_info: dict[str, Any] = {"ok": False, "skipped": "not_requested"}
        if use_vision and self.vision_diagnostics:
            vision_info = await self.diagnose_with_vision(
                f"Diagnose visible errors related to {exc_type}: {msg[:120]}"
            )

        result: dict[str, Any] = {
            "ok": True,
            "sig": sig,
            "exc_type": exc_type,
            "file": rel,
            "line": line_no,
            "error": msg,
            "references": refs,
            "vision": {
                "ok": bool(vision_info.get("ok")),
                "description": str(vision_info.get("description", ""))[:400],
                "skipped": vision_info.get("skipped"),
            },
            "status": "diagnosed",
            "applied": False,
        }

        if self.self_dev is not None and rel and adapter is not None:
            try:
                self.self_dev._validate_target(rel)
            except ValueError as val_exc:
                result["status"] = "protected_path_skipped"
                result["reason"] = str(val_exc)
                self._append_log({"tier": "B_heal", "context": context, **result})
                return result

            ref_lines = "\n".join(f"- [{h['repo']}] {h['file']}: {h['snippet']}" for h in refs["repo_hits"][:4])
            vis_note = f"\nScreen vision clue: {vision_info['description'][:300]}" if vision_info.get("ok") else ""
            goal = (
                f"Fix {exc_type} near line {line_no}: {msg}.{vis_note}\n"
                f"Relevant local GitHub repo references:\n{ref_lines or '- (none)'}\n"
                "Make the smallest safe fix that preserves existing behavior."
            )
            draft_res = await self.self_dev.draft_patch_with_model(
                rel,
                goal,
                adapter,
                model_kwargs=model_kwargs or {},
            )
            result["draft_ok"] = bool(draft_res.get("ok"))
            if draft_res.get("ok"):
                draft = draft_res["draft"]
                result["draft_id"] = draft["draft_id"]
                result["summary"] = draft["summary"]
                if self.auto_apply_code_patches:
                    apply_res = self.self_dev.apply_draft(draft["draft_id"], run_verify=True)
                    result["applied"] = bool(apply_res.get("ok"))
                    result["rolled_back"] = bool(apply_res.get("rolled_back"))
                    result["status"] = "healed_verified" if apply_res.get("ok") else "auto_rolled_back"
                    if apply_res.get("ok") and rel.endswith(".py"):
                        result["needs_restart"] = True
                        self.request_supervised_reload(f"Verified self-heal patch {draft['draft_id']}", rel)
                else:
                    result["status"] = "draft_staged_awaiting_approval"
            else:
                result["status"] = "draft_failed"
                result["draft_error"] = redact_secrets(str(draft_res.get("error", ""))[:220])

        self._append_log(
            {
                "tier": "B_heal",
                "context": context,
                "sig": sig,
                "file": rel,
                "line": line_no,
                "status": result["status"],
                "applied": result["applied"],
                "repos_checked": len(refs["repos_checked"]),
                "vision_ok": result["vision"]["ok"],
                "error": msg[:220],
            }
        )
        return result
