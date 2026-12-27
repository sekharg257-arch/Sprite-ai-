from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sprite_core.policy import redact_secrets

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "dist", "build", "target"})
_TEXT_EXTS = frozenset(
    {".md", ".py", ".ts", ".tsx", ".js", ".jsx", ".rs", ".toml", ".yaml", ".yml", ".json", ".txt", ".css", ".html", ".sh", ".ps1"}
)
_MAX_SCAN_FILES = 400
_MAX_FILE_BYTES = 4_000_000


@dataclass(frozen=True)
class EngineSpec:
    repo_id: str
    category: str
    capability: str
    mode: str
    module_check: str | None = None
    binary_check: str | None = None
    install_hint: str = ""
    default_enabled: bool = True
    license_note: str = ""


# Truthful, probe-backed specs for vendored repos in 13_vendor_reference/
ENGINE_SPECS: dict[str, EngineSpec] = {
    "faster-whisper": EngineSpec(
        "faster-whisper", "voice", "Offline CPU int8 speech-to-text transcription (0 GB VRAM)",
        "wired_live", module_check="faster_whisper", install_hint="uv pip install faster-whisper",
    ),
    "openwakeword": EngineSpec(
        "openWakeWord", "voice", "Offline CPU wake-word detector engine",
        "wired_live", module_check="openwakeword", install_hint="uv pip install openwakeword",
    ),
    "piper": EngineSpec(
        "piper", "voice", "Offline neural TTS (edge-tts neural fallback active now)",
        "needs_binary", module_check="piper", binary_check="piper",
        install_hint="Install piper binary/voices or use built-in edge-tts neural voice",
        default_enabled=False,
    ),
    "personaplex": EngineSpec(
        "personaplex", "voice", "NVIDIA full-duplex voice (cloud Gemini Live / OpenAI Realtime bridge active)",
        "needs_gpu_24gb", install_hint="Requires 24GB VRAM locally; use Start Duplex in HUD on RTX 3050 6GB",
        default_enabled=False,
    ),
    "retrieval-based-voice-conversion-webui": EngineSpec(
        "Retrieval-based-Voice-Conversion-WebUI", "voice", "RVC voice conversion model pipeline (optional heavy GPU sidecar)",
        "needs_gpu_24gb", install_hint="Heavy PyTorch/CUDA stack; keep disabled on 6GB VRAM during Ollama chat",
        default_enabled=False,
    ),
    "watchdog": EngineSpec(
        "watchdog", "desktop", "Real-time filesystem observer watching data/notes events",
        "wired_live", module_check="watchdog", install_hint="uv pip install watchdog",
    ),
    "windows-use": EngineSpec(
        "Windows-Use", "desktop", "Real Windows window list, active title, focus control & screen capture (pywin32/pygetwindow)",
        "wired_live", module_check="pygetwindow", install_hint="Uses installed pywin32 + pygetwindow + mss",
    ),
    "pyauto-desktop": EngineSpec(
        "pyauto-desktop", "desktop", "Screen capture (mss), cursor telemetry & HITL-gated GUI actions (pyautogui)",
        "wired_live", module_check="pyautogui", install_hint="Uses installed pyautogui + mss",
    ),
    "windows-mcp": EngineSpec(
        "Windows-MCP", "desktop", "CursorTouch Windows MCP server (requires Python >=3.14; venv is 3.11)",
        "python_mismatch", module_check="windows_mcp",
        install_hint="Needs separate Python 3.14 venv; Windows-Use bridge covers window control on 3.11",
        default_enabled=False,
    ),
    "deskdive": EngineSpec(
        "DeskDive", "desktop", "Native desktop MCP client pattern & HITL approval wrapper",
        "active_builtin", module_check="mss", install_hint="Built-in sprite_desktop + live mss/pygetwindow tools",
    ),
    "openultron": EngineSpec(
        "OpenUltron", "desktop", "GUI Pilot loop & Human-in-the-Loop SHA-256 confirmation gate",
        "active_builtin", install_hint="Active natively in sprite_core.policy & ApprovalModal",
    ),
    "freefall": EngineSpec(
        "freefall", "desktop", "Emergency kill-switch abort & desktop pilot fallback patterns",
        "active_builtin", install_hint="Active natively in sprite_core.router.kill()",
    ),
    "browser-use": EngineSpec(
        "browser-use", "browser", "Browser automation agent (requires isolated browser-use CLI venv; obscura pattern built-in)",
        "optional_agent", module_check="browser_use",
        install_hint="Optional full CLI: isolated uv venv for browser-use (avoids core venv conflicts)",
        default_enabled=False,
    ),
    "obscura": EngineSpec(
        "obscura", "browser", "Lightweight headless CDP browser runner pattern (untrusted_web tagged)",
        "active_builtin", install_hint="Built-in sprite_browser.obscura_runner",
    ),
    "openjarvis": EngineSpec(
        "OpenJarvis", "orchestration", "Core async router, Ollama GPU-0 adapter & MCP tool bus spine",
        "active_builtin", module_check="ollama", install_hint="Running natively as SpriteCore spine",
    ),
    "hermes-agent": EngineSpec(
        "hermes-agent", "orchestration", "Agent orchestration & skill-dispatch patterns",
        "active_builtin", install_hint="Integrated into SpriteBrain + live repo search",
    ),
    "ultron": EngineSpec(
        "Ultron", "ui_media", "5-state holographic orb HUD (IDLE/LISTENING/THINKING/SPEAKING/EXECUTING)",
        "active_builtin", install_hint="Running live in 10_ui_hud OrbCanvas.tsx",
    ),
    "mem0": EngineSpec(
        "mem0", "memory", "3-tier memory architecture (L1 buffer + SQLite facts + FTS5/KG)",
        "active_builtin", install_hint="Active natively in sprite_memory.store.ThreeTierMemory",
    ),
    "openviking": EngineSpec(
        "OpenViking", "memory", "AGPLv3 context-engine reference (isolated sidecar, searchable read-only)",
        "license_isolated", license_note="AGPLv3",
        install_hint="Kept disabled as sidecar to honor AGPLv3 boundary; files remain searchable",
        default_enabled=False,
    ),
    "agentmemory": EngineSpec(
        "agentmemory", "memory", "Elastic-2.0 memory runtime reference (isolated sidecar, searchable read-only)",
        "license_isolated", license_note="Elastic-2.0",
        install_hint="Kept disabled as sidecar to honor Elastic-2.0 boundary; files remain searchable",
        default_enabled=False,
    ),
    "mnemebrain-lite": EngineSpec(
        "mnemebrain-lite", "memory", "Lightweight cognitive memory & recall patterns",
        "searchable_repo", install_hint="Inspect/search files live via engine_repo_search",
    ),
    "graphify": EngineSpec(
        "graphify", "memory", "Code/document knowledge graph builder",
        "optional_agent", module_check="graphify",
        install_hint="uv pip install graphifyy (Python >=3.11.5 supported)",
        default_enabled=False,
    ),
    "open-interpreter": EngineSpec(
        "open-interpreter", "exec", "Sandboxed code execution patterns (HITL-gated terminal active)",
        "active_builtin", install_hint="Quarantined execution patterns active in sprite_exec",
    ),
    "open-interpreter-rs": EngineSpec(
        "open-interpreter-rs", "exec", "Apache-2.0 Rust interpreter worker adapter (needs cargo to build binary)",
        "needs_binary", binary_check="cargo",
        install_hint="Install Rust toolchain (rustup) to compile native worker binary",
        default_enabled=False,
    ),
    "noca": EngineSpec(
        "NOCA", "exec", "OpenShell WSL2 sandbox compose override",
        "needs_binary", binary_check="docker",
        install_hint="Install Docker Desktop/WSL2 engine to launch NOCA sandbox sidecar",
        default_enabled=False,
    ),
    "scrcpy": EngineSpec(
        "scrcpy", "android", "Android screen mirroring & ADB device bridge (adb.exe live now)",
        "wired_live", binary_check="adb",
        install_hint="ADB live! Optional screen mirror: winget install Genymobile.scrcpy",
    ),
    "ui-ux-pro-max-skill": EngineSpec(
        "ui-ux-pro-max-skill", "ui_media", "Searchable design tokens, styles, palettes & UX rules",
        "wired_live", install_hint="Live file search wired via engine_repo_search",
    ),
    "diagram-design": EngineSpec(
        "diagram-design", "knowledge", "Searchable architecture diagram & Mermaid templates",
        "wired_live", install_hint="Live file search wired via engine_repo_search",
    ),
    "scientific-agent-skills": EngineSpec(
        "scientific-agent-skills", "knowledge", "Searchable scientific research & lab workflow skills",
        "wired_live", install_hint="Live file search wired via engine_repo_search",
    ),
    "anthropic-cybersecurity-skills": EngineSpec(
        "Anthropic-Cybersecurity-Skills", "knowledge", "Searchable defensive security audit checklists & skills",
        "wired_live", install_hint="Live file search wired via engine_repo_search",
    ),
    "superpowers": EngineSpec(
        "superpowers", "knowledge", "Searchable TDD, planning & engineering workflow skills",
        "wired_live", install_hint="Live file search wired via engine_repo_search",
    ),
    "open-generative-ai": EngineSpec(
        "Open-Generative-AI", "ui_media", "Media/Creator Studio workflow references (Pillow+edge-tts pack builder active)",
        "active_builtin", install_hint="Local Shorts/Reels pack builder live in media_studio.py",
    ),
    "smolagents": EngineSpec(
        "smolagents", "agents", "Lightweight HuggingFace Python code-agent library",
        "optional_agent", module_check="smolagents", install_hint="uv pip install smolagents",
        default_enabled=False,
    ),
    "aider": EngineSpec(
        "aider", "agents", "AI pair-programming CLI reference",
        "optional_agent", module_check="aider", binary_check="aider", install_hint="uv tool install aider-chat",
        default_enabled=False,
    ),
    "composio": EngineSpec(
        "composio", "agents", "Multi-app OAuth tool connector SDK reference",
        "optional_agent", module_check="composio", install_hint="uv pip install composio (needs per-app OAuth)",
        default_enabled=False,
    ),
    "letta": EngineSpec(
        "letta", "agents", "Long-term stateful agent memory architecture reference",
        "searchable_repo", install_hint="Live file search wired via engine_repo_search",
    ),
    "rasa": EngineSpec(
        "rasa", "agents", "NLU intent/dialogue framework reference",
        "optional_agent", module_check="rasa", install_hint="Heavy ML stack; best kept in isolated venv if needed",
        default_enabled=False,
    ),
    "realtimestt": EngineSpec(
        "RealtimeSTT", "voice", "Low-latency local streaming STT (faster-whisper + VAD)",
        "optional_agent", module_check="RealtimeSTT",
        install_hint="Keep in isolated venv (pulls torch 2.16 & downgrades websockets); faster-whisper + Gemini Live already active",
        default_enabled=False,
    ),
    "realtimetts": EngineSpec(
        "RealtimeTTS", "voice", "Low-latency streaming TTS engine (stream2sentence + multi-backend)",
        "wired_live", module_check="RealtimeTTS",
        install_hint="uv pip install RealtimeTTS (zero conflicts, Apache-2.0)",
    ),
    "pipecat": EngineSpec(
        "pipecat", "voice", "Real-time conversational voice & multimodal pipeline framework",
        "optional_agent", module_check="pipecat",
        install_hint="Keep in isolated venv (downgrades protobuf 7→6); Gemini Live / OpenAI Realtime Duplex bridge already live",
        default_enabled=False,
    ),
    "openedai-speech": EngineSpec(
        "openedai-speech", "voice", "AGPLv3 OpenAI-compatible TTS server reference (isolated Docker sidecar)",
        "license_isolated", license_note="AGPLv3",
        install_hint="Kept isolated for AGPLv3 boundary; built-in piper.exe & edge-tts already available",
        default_enabled=False,
    ),
    "public-apis": EngineSpec(
        "public-apis", "knowledge", "Curated directory of free/public REST APIs across categories (searchable live)",
        "wired_live", license_note="MIT",
        install_hint="Live file search wired via engine_repo_search",
    ),
    "public-api-lists": EngineSpec(
        "public-api-lists", "knowledge", "Structured list of public developer APIs (searchable live)",
        "wired_live", license_note="MIT",
        install_hint="Live file search wired via engine_repo_search",
    ),
    "api-mega-list": EngineSpec(
        "API-mega-list", "knowledge", "Categorized catalog of 11,860+ APIs & 289 MCP servers (read-only reference)",
        "wired_live", license_note="unspecified (read-only reference)",
        install_hint="Live file search wired via engine_repo_search",
    ),
    "hermes-agent-self-evolution": EngineSpec(
        "hermes-agent-self-evolution", "orchestration", "Hermes evolutionary prompt/instruction evaluation & regression harness",
        "searchable_repo", license_note="MIT",
        install_hint="Inspect/search files live via engine_repo_search",
    ),
    "hermes-official-plugins": EngineSpec(
        "hermes-official-plugins", "agents", "25+ official Hermes plugin references (Google, Spotify, HomeAssistant, security, MCP, memory-wiki)",
        "searchable_repo", license_note="MIT",
        install_hint="Inspect/search files live via engine_repo_search",
    ),
    "hermes-webui": EngineSpec(
        "hermes-webui", "ui_media", "Lightweight Python + vanilla JS 3-panel WebUI reference for Hermes Agent",
        "searchable_repo", license_note="MIT",
        install_hint="Inspect/search files live via engine_repo_search",
    ),
}


def _module_available(mod_name: str | None) -> bool:
    if not mod_name:
        return False
    return importlib.util.find_spec(mod_name) is not None


class RepoEngineRegistry:
    """Probe-backed registry turning all vendored repos into real ON/OFF controllable tools."""

    def __init__(self, vendor_root: Path, state_path: Path, data_dir: Path, *, repo_index: Any | None = None) -> None:
        self.vendor_root = vendor_root
        self.state_path = state_path
        self.data_dir = data_dir
        self.repo_index = repo_index
        self._states: dict[str, bool] = {}
        self._watch_events: deque[dict[str, str]] = deque(maxlen=60)
        self._observer: Any | None = None
        self._watch_lock = threading.Lock()
        self._load_states()

    def _load_states(self) -> None:
        if not self.state_path.is_file():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(raw, dict):
            self._states = {str(k).lower(): bool(v) for k, v in raw.items()}

    def _save_states(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self._states, indent=2, sort_keys=True), encoding="utf-8")

    def _spec_for(self, repo_name: str) -> EngineSpec:
        key = repo_name.strip().lower()
        if key in ENGINE_SPECS:
            return ENGINE_SPECS[key]
        return EngineSpec(
            repo_id=repo_name,
            category="knowledge",
            capability=f"Live file-searchable reference repo ({repo_name})",
            mode="searchable_repo",
            install_hint="Inspect/search real files via engine_repo_search",
            default_enabled=True,
        )

    def is_enabled(self, repo_name: str) -> bool:
        key = repo_name.strip().lower()
        if key in self._states:
            return self._states[key]
        return self._spec_for(repo_name).default_enabled

    def set_enabled(self, repo_name: str, enabled: bool) -> dict[str, Any]:
        key = repo_name.strip().lower()
        spec = self._spec_for(repo_name)
        if spec.mode == "license_isolated" and enabled:
            return {
                "ok": False,
                "repo": spec.repo_id,
                "enabled": False,
                "error": f"Blocked: {spec.license_note} sidecar stays isolated from core process.",
            }
        self._states[key] = bool(enabled)
        self._save_states()
        if key == "watchdog":
            if enabled:
                self.start_watcher()
            else:
                self.stop_watcher()
        return {"ok": True, "repo": spec.repo_id, "enabled": self._states[key], "status": self._compute_status(spec)}

    def _compute_status(self, spec: EngineSpec) -> str:
        if spec.mode == "license_isolated":
            return "license_isolated"
        if spec.mode == "python_mismatch":
            return "python_mismatch" if sys.version_info < (3, 14) else ("live_ready" if _module_available(spec.module_check) else "needs_install")
        if spec.mode == "needs_gpu_24gb":
            return "needs_gpu_24gb"
        if spec.mode == "active_builtin":
            return "active_builtin"
        if spec.mode == "wired_live":
            if spec.module_check and _module_available(spec.module_check):
                return "live_ready"
            if spec.binary_check and shutil.which(spec.binary_check):
                return "live_ready"
            if not spec.module_check and not spec.binary_check:
                return "live_ready"
            return "needs_install"
        if spec.mode == "needs_binary":
            return "live_ready" if (spec.binary_check and shutil.which(spec.binary_check)) or _module_available(spec.module_check) else "needs_binary"
        if spec.mode == "optional_agent":
            return "live_ready" if _module_available(spec.module_check) or (spec.binary_check and shutil.which(spec.binary_check)) else "needs_install"
        return "searchable"

    def _discover_repo_names(self) -> list[str]:
        if not self.vendor_root.is_dir():
            return sorted(spec.repo_id for spec in ENGINE_SPECS.values())
        return [p.name for p in sorted(self.vendor_root.iterdir()) if p.is_dir()]

    def list_engines(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for repo_name in self._discover_repo_names():
            spec = self._spec_for(repo_name)
            status = self._compute_status(spec)
            repo_dir = self.vendor_root / repo_name
            out.append(
                {
                    "id": repo_name.lower(),
                    "name": repo_name,
                    "category": spec.category,
                    "capability": spec.capability,
                    "status": status,
                    "enabled": self.is_enabled(repo_name),
                    "present": repo_dir.is_dir(),
                    "module_installed": _module_available(spec.module_check),
                    "binary_installed": bool(spec.binary_check and shutil.which(spec.binary_check)),
                    "install_hint": spec.install_hint,
                    "license_note": spec.license_note,
                    "watcher_running": self.watcher_running() if repo_name.lower() == "watchdog" else False,
                }
            )
        return out

    def summary_counts(self) -> dict[str, int]:
        items = self.list_engines()
        return {
            "total": len(items),
            "enabled": sum(1 for i in items if i["enabled"]),
            "live_ready": sum(1 for i in items if i["status"] in {"live_ready", "active_builtin"}),
            "searchable": sum(1 for i in items if i["status"] == "searchable"),
            "needs_setup": sum(1 for i in items if i["status"] in {"needs_install", "needs_binary", "python_mismatch", "needs_gpu_24gb"}),
            "isolated": sum(1 for i in items if i["status"] == "license_isolated"),
        }

    # --- Live watchdog file observer ---
    def watcher_running(self) -> bool:
        return self._observer is not None and bool(getattr(self._observer, "is_alive", lambda: False)())

    def start_watcher(self, watch_dir: Path | None = None) -> dict[str, Any]:
        if not self.is_enabled("watchdog"):
            return {"ok": False, "error": "watchdog_disabled"}
        if not _module_available("watchdog"):
            return {"ok": False, "error": "watchdog_not_installed"}
        target = watch_dir or (self.data_dir / "notes")
        target.mkdir(parents=True, exist_ok=True)
        with self._watch_lock:
            if self.watcher_running():
                return {"ok": True, "running": True, "watch_dir": str(target)}
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer

            buf = self._watch_events

            class _Handler(FileSystemEventHandler):
                def on_any_event(self, event: Any) -> None:
                    if getattr(event, "is_directory", False):
                        return
                    buf.appendleft(
                        {
                            "event": str(getattr(event, "event_type", "changed")),
                            "path": str(getattr(event, "src_path", "")),
                            "ts": datetime.now(UTC).isoformat(),
                        }
                    )

            obs = Observer()
            obs.schedule(_Handler(), str(target), recursive=True)
            obs.daemon = True
            obs.start()
            self._observer = obs
        return {"ok": True, "running": True, "watch_dir": str(target)}

    def stop_watcher(self) -> dict[str, Any]:
        with self._watch_lock:
            obs = self._observer
            self._observer = None
        if obs is not None:
            obs.stop()
            obs.join(timeout=2.0)
        return {"ok": True, "running": False}

    def recent_watch_events(self, limit: int = 15) -> list[dict[str, str]]:
        return list(self._watch_events)[: max(1, limit)]

    # --- Live Windows-Use / pygetwindow + mss screenshot tools ---
    def list_open_windows(self, limit: int = 25) -> dict[str, Any]:
        if not self.is_enabled("Windows-Use"):
            return {"ok": False, "error": "windows_use_disabled"}
        if not _module_available("pygetwindow"):
            return {"ok": False, "error": "pygetwindow_not_installed"}
        import pygetwindow as gw

        titles = [str(w.title).strip() for w in gw.getAllWindows() if str(getattr(w, "title", "")).strip()]
        dedup = list(dict.fromkeys(titles))[: max(1, limit)]
        return {"ok": True, "windows": dedup, "count": len(dedup)}

    def active_window_title(self) -> dict[str, Any]:
        if not self.is_enabled("Windows-Use"):
            return {"ok": False, "error": "windows_use_disabled"}
        if not _module_available("pygetwindow"):
            return {"ok": False, "error": "pygetwindow_not_installed"}
        import pygetwindow as gw

        win = gw.getActiveWindow()
        return {"ok": True, "title": str(win.title).strip() if win and getattr(win, "title", "") else ""}

    def focus_window(self, query: str) -> dict[str, Any]:
        if not self.is_enabled("Windows-Use"):
            return {"ok": False, "error": "windows_use_disabled"}
        q = query.strip().lower()
        if not q:
            return {"ok": False, "error": "empty_window_query"}
        if not _module_available("pygetwindow"):
            return {"ok": False, "error": "pygetwindow_not_installed"}
        import pygetwindow as gw

        for win in gw.getAllWindows():
            title = str(getattr(win, "title", "")).strip()
            if q in title.lower():
                try:
                    win.activate()
                    return {"ok": True, "focused": title}
                except Exception as exc:
                    return {"ok": False, "error": redact_secrets(str(exc)), "matched": title}
        return {"ok": False, "error": f"window_not_found:{query}"}

    def capture_screen(self) -> dict[str, Any]:
        if not (self.is_enabled("pyauto-desktop") or self.is_enabled("Windows-Use") or self.is_enabled("DeskDive")):
            return {"ok": False, "error": "desktop_capture_disabled"}
        shots_dir = self.data_dir / "screenshots"
        shots_dir.mkdir(parents=True, exist_ok=True)
        out_path = shots_dir / f"screen_{int(time.time())}.png"
        if _module_available("mss"):
            import mss
            import mss.tools

            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                img = sct.grab(mon)
                mss.tools.to_png(img.rgb, img.size, output=str(out_path))
                return {"ok": True, "path": str(out_path), "width": img.width, "height": img.height, "engine": "mss"}
        from PIL import ImageGrab

        shot = ImageGrab.grab()
        shot.save(str(out_path))
        return {"ok": True, "path": str(out_path), "width": shot.width, "height": shot.height, "engine": "pillow"}

    # --- Live ADB device bridge (argv only, zero shell=True) ---
    def adb_devices(self) -> dict[str, Any]:
        if not self.is_enabled("scrcpy"):
            return {"ok": False, "error": "android_bridge_disabled"}
        adb_bin = shutil.which("adb")
        if adb_bin is None:
            return {"ok": False, "error": "adb_not_installed"}
        proc = subprocess.run(  # noqa: S603
            [adb_bin, "devices"],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        lines = [ln.strip() for ln in proc.stdout.splitlines()[1:] if ln.strip()]
        devices = [ln.split()[0] for ln in lines if "\tdevice" in ln or ln.endswith("device")]
        return {"ok": proc.returncode == 0, "devices": devices, "scrcpy_installed": bool(shutil.which("scrcpy"))}

    # --- Real read-only content search & reader across ALL 52 vendored repos ---
    def _resolve_repo_dir(self, repo_name: str) -> Path | None:
        cleaned = repo_name.strip()
        if not cleaned or ".." in cleaned or "/" in cleaned or "\\" in cleaned:
            return None
        if not self.vendor_root.is_dir():
            return None
        target = self.vendor_root / cleaned
        if target.is_dir():
            return target
        low = cleaned.lower()
        for child in self.vendor_root.iterdir():
            if child.is_dir() and child.name.lower() == low:
                return child
        return None

    def _quick_file_count(self, repo_dir: Path, cap: int = 500) -> int:
        count = 0
        for _root, dirs, files in os.walk(repo_dir):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            count += len(files)
            if count >= cap:
                return cap
        return count

    def search_repo_files(self, repo_name: str, query: str, *, max_hits: int = 10) -> dict[str, Any]:
        if not self.is_enabled(repo_name):
            return {"ok": False, "error": f"engine_disabled:{repo_name}"}
        repo_dir = self._resolve_repo_dir(repo_name)
        if repo_dir is None:
            return {"ok": False, "error": f"repo_not_found:{repo_name}"}
        terms = [t for t in re.findall(r"[a-z0-9_]+", query.lower()) if len(t) >= 2]
        if not terms:
            return {"ok": False, "error": "empty_search_query"}
        if self.repo_index is not None:
            try:
                fts = self.repo_index.search(query, repo=repo_dir.name, limit=max_hits)
                if fts.get("ok") and fts.get("hits"):
                    return {"ok": True, "repo": repo_dir.name, "query": query, "source": "fts5", "elapsed_ms": fts.get("elapsed_ms", 0.0), "hits": fts["hits"]}
            except Exception as exc:
                logging.getLogger(__name__).debug("FTS5 search fallback for %s: %s", repo_dir.name, exc)
        hits: list[dict[str, Any]] = []
        scanned = 0
        for root, dirs, files in os.walk(repo_dir):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            for fname in files:
                if scanned >= _MAX_SCAN_FILES or len(hits) >= max_hits:
                    break
                fpath = Path(root) / fname
                if fpath.suffix.lower() not in _TEXT_EXTS:
                    continue
                if fpath.stat().st_size > _MAX_FILE_BYTES:
                    continue
                scanned += 1
                text = fpath.read_text(encoding="utf-8", errors="ignore")
                low = text.lower()
                score = sum(low.count(t) for t in terms)
                if score <= 0:
                    continue
                first_idx = min((low.find(t) for t in terms if t in low), default=0)
                snippet = redact_secrets(" ".join(text[max(0, first_idx - 60) : first_idx + 180].split()))
                hits.append(
                    {
                        "file": str(fpath.relative_to(repo_dir)).replace("\\", "/"),
                        "score": score,
                        "snippet": snippet,
                    }
                )
            if scanned >= _MAX_SCAN_FILES or len(hits) >= max_hits:
                break
        hits.sort(key=lambda h: int(h["score"]), reverse=True)
        return {"ok": True, "repo": repo_dir.name, "query": query, "scanned": scanned, "hits": hits[:max_hits]}

    def read_repo_file(self, repo_name: str, rel_path: str, *, max_chars: int = 2400) -> dict[str, Any]:
        if not self.is_enabled(repo_name):
            return {"ok": False, "error": f"engine_disabled:{repo_name}"}
        repo_dir = self._resolve_repo_dir(repo_name)
        if repo_dir is None:
            return {"ok": False, "error": f"repo_not_found:{repo_name}"}
        root_resolved = repo_dir.resolve()
        candidate = (repo_dir / rel_path.lstrip("/\\")).resolve()
        if not candidate.is_relative_to(root_resolved) or not candidate.is_file():
            return {"ok": False, "error": "invalid_or_missing_path"}
        raw = candidate.read_text(encoding="utf-8", errors="ignore")[: max(100, max_chars)]
        return {
            "ok": True,
            "repo": repo_dir.name,
            "file": str(candidate.relative_to(root_resolved)).replace("\\", "/"),
            "content": redact_secrets(raw),
        }

    # --- Real lazy CPU-only faster-whisper transcription ---
    def whisper_transcribe_file(self, audio_path: str, *, model_size: str = "base.en") -> dict[str, Any]:
        if not self.is_enabled("faster-whisper"):
            return {"ok": False, "error": "faster_whisper_disabled"}
        if not _module_available("faster_whisper"):
            return {"ok": False, "error": "faster_whisper_not_installed"}
        path = Path(audio_path)
        if not path.is_file():
            return {"ok": False, "error": "audio_file_not_found"}
        from faster_whisper import WhisperModel

        model = WhisperModel(model_size, device="cpu", compute_type="int8")
        segments, info = model.transcribe(str(path), beam_size=1)
        text = " ".join(seg.text.strip() for seg in segments).strip()
        return {"ok": True, "text": text, "language": getattr(info, "language", "en"), "device": "cpu_int8"}

    # --- Live per-engine probe for the HUD "Test" button ---
    def probe_engine(self, repo_name: str) -> dict[str, Any]:
        key = repo_name.strip().lower()
        spec = self._spec_for(repo_name)
        status = self._compute_status(spec)
        repo_dir = self._resolve_repo_dir(repo_name)
        detail: dict[str, Any] = {
            "ok": True,
            "repo": spec.repo_id,
            "status": status,
            "enabled": self.is_enabled(repo_name),
            "module_installed": _module_available(spec.module_check),
            "binary_installed": bool(spec.binary_check and shutil.which(spec.binary_check)),
            "install_hint": spec.install_hint,
        }
        if repo_dir is not None:
            detail["files_on_disk"] = self._quick_file_count(repo_dir)
        if key == "windows-use" and status == "live_ready":
            detail["live_check"] = self.active_window_title()
        elif key == "watchdog":
            detail["live_check"] = {"running": self.watcher_running(), "events": len(self._watch_events)}
        elif key == "scrcpy":
            detail["live_check"] = self.adb_devices()
        elif key == "pyauto-desktop" and _module_available("pyautogui"):
            import pyautogui

            sz = pyautogui.size()
            detail["live_check"] = {"screen": f"{sz.width}x{sz.height}"}
        return detail
