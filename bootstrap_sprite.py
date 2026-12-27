#!/usr/bin/env python3
"""
SPRITE v2 — Spider Protocol bootstrap.

Usage:
    python bootstrap_sprite.py

Creates ./sprite-v2/ with every source file, config, test, and launcher.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "sprite-v2"

FILES: dict[str, str] = {

    # ------------------------------------------------------------------
    "pyproject.toml": r'''[project]
name = "sprite-v2"
version = "2.1.0"
description = "SPRITE v2 — Spider Protocol: local-first Windows Voice OS Agent"
requires-python = ">=3.11,<3.14"
dependencies = []

[project.optional-dependencies]
desktop = [
    "pywinauto>=0.6.8; sys_platform == 'win32'",
    "pyautogui>=0.9.54; sys_platform == 'win32'",
    "pygetwindow>=0.0.9; sys_platform == 'win32'",
]
dev = ["pytest>=8.0"]

[project.scripts]
sprite = "sprite_app:main"

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
pythonpath = ["."]
''',

    # ------------------------------------------------------------------
    "sprite.toml": r'''[sprite]
host = "127.0.0.1"
port = 8000
model = ""
timeout = 120.0
redact = true
open_browser = true
ultron_cmd = ""
repo = ""
''',

    # ------------------------------------------------------------------
    ".gitignore": r'''.venv/
__pycache__/
*.pyc
.pytest_cache/
*.egg-info/
dist/
build/
''',

    # ------------------------------------------------------------------
    "README.md": r'''# SPRITE v2 — Spider Protocol

Local-first Windows Voice OS Agent. Thin, zero-dependency front-end over
OpenUltron / OpenJarvis with a Skydive-style desktop control layer.

## Install

```powershell
git clone https://github.com/codeWithNitish01/OpenUltron.git C:\dev\OpenUltron
cd C:\dev\OpenUltron
uv sync --all-extras
ollama pull qwen3.5:2b
uv run ultron init --engine ollama --no-download --no-analytics --force

cd C:\dev\sprite-v2
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[desktop,dev]"
$env:SPRITE_ULTRON_REPO = "C:\dev\OpenUltron"
```

## Run

```powershell
python sprite_app.py doctor
python sprite_app.py chat "hello"
python sprite_app.py desktop "open Notepad and type hello" --yes
python sprite_app.py gui
.\SpriteOS.cmd
```
''',

    # ------------------------------------------------------------------
    "sprite/__init__.py": r'''"""SPRITE v2 — Spider Protocol."""
__version__ = "2.1.0"
''',

    # ------------------------------------------------------------------
    "sprite/config.py": r'''from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

SPRITE_HOME = Path(os.environ.get("SPRITE_HOME", Path.home() / ".sprite"))
CONFIG_PATH = SPRITE_HOME / "config.toml"
OPENJARVIS_HOME = Path(os.environ.get("OPENJARVIS_HOME", Path.home() / ".openjarvis"))
ULTRON_MEMORY_DB = OPENJARVIS_HOME / "memory.db"

_FIELDS = ("host", "port", "model", "timeout", "redact",
           "open_browser", "ultron_cmd", "repo")


@dataclass
class SpriteConfig:
    host: str = "127.0.0.1"
    port: int = 8000
    model: str = ""
    timeout: float = 120.0
    redact: bool = True
    open_browser: bool = True
    ultron_cmd: str = ""
    repo: str = ""

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"


def _coerce(existing, value):
    if isinstance(existing, bool):
        return bool(value)
    if isinstance(existing, int):
        try:
            return int(value)
        except (TypeError, ValueError):
            return existing
    if isinstance(existing, float):
        try:
            return float(value)
        except (TypeError, ValueError):
            return existing
    return str(value)


def load_config(path: Path | None = None) -> SpriteConfig:
    cfg = SpriteConfig()
    p = path or CONFIG_PATH
    if p.exists():
        try:
            with p.open("rb") as fh:
                data = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError):
            data = {}
        section = data.get("sprite", data) if isinstance(data, dict) else {}
        for key in _FIELDS:
            if key in section:
                setattr(cfg, key, _coerce(getattr(cfg, key), section[key]))

    if os.environ.get("SPRITE_HOST"):
        cfg.host = os.environ["SPRITE_HOST"]
    if os.environ.get("SPRITE_PORT"):
        try:
            cfg.port = int(os.environ["SPRITE_PORT"])
        except ValueError:
            pass
    if os.environ.get("SPRITE_MODEL"):
        cfg.model = os.environ["SPRITE_MODEL"]
    if os.environ.get("SPRITE_ULTRON_REPO"):
        cfg.repo = os.environ["SPRITE_ULTRON_REPO"]
    return cfg
''',

    # ------------------------------------------------------------------
    "sprite/security.py": r'''from __future__ import annotations

import re

CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
OTP_RE = re.compile(
    r"(?i)\b(?:otp|one[ -]?time|verification|passcode|pin|code)\b"
    r"[^0-9]{0,16}(\d{4,8})\b"
)
SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|secret|token|password|passwd|authorization)\b"
    r"\s*[:=]\s*([^\s,;]+)"
)
BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}")
KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|nvapi-[A-Za-z0-9_-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"
)


def luhn_valid(number: str) -> bool:
    digits = [int(c) for c in re.sub(r"\D", "", number)]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def redact(text: str, enabled: bool = True) -> tuple[str, list[str]]:
    if not enabled or not text:
        return text, []
    findings: list[str] = []

    def _card(match: re.Match[str]) -> str:
        if luhn_valid(match.group(0)):
            findings.append("CARD")
            return "[REDACTED:CARD]"
        return match.group(0)

    text = CARD_RE.sub(_card, text)

    def _otp(match: re.Match[str]) -> str:
        findings.append("OTP")
        return "[REDACTED:OTP]"

    text = OTP_RE.sub(_otp, text)

    def _bearer(match: re.Match[str]) -> str:
        findings.append("BEARER")
        return "Bearer [REDACTED:TOKEN]"

    text = BEARER_RE.sub(_bearer, text)

    def _secret(match: re.Match[str]) -> str:
        findings.append("SECRET")
        return f"{match.group(1)}=[REDACTED:SECRET]"

    text = SECRET_RE.sub(_secret, text)

    def _key(match: re.Match[str]) -> str:
        findings.append("API_KEY")
        return "[REDACTED:API_KEY]"

    text = KEY_RE.sub(_key, text)
    return text, findings
''',

    # ------------------------------------------------------------------
    "sprite/client.py": r'''from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Iterator


class UltronError(RuntimeError):
    """OpenUltron backend is unreachable or returned an error."""


class UltronClient:
    def __init__(self, base_url: str = "http://127.0.0.1:8000", timeout: float = 120.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._model: str | None = None

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, bytes]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise UltronError(f"HTTP {exc.code} {path}: {body[:400]}") from exc
        except urllib.error.URLError as exc:
            raise UltronError(f"Cannot reach Ultron at {url}: {exc.reason}") from exc
        except TimeoutError as exc:
            raise UltronError(f"Timed out contacting {url}") from exc

    def health(self) -> dict[str, Any]:
        last: Exception | None = None
        for path in ("/health", "/v1/health", "/api/health"):
            try:
                status, body = self._request("GET", path, timeout=3.0)
                if status == 200:
                    try:
                        return json.loads(body or b"{}")
                    except json.JSONDecodeError:
                        return {"status": "ok"}
            except UltronError as exc:
                last = exc
        raise last or UltronError("No health endpoint responded")

    def models(self) -> list[dict[str, Any]]:
        _, body = self._request("GET", "/v1/models")
        try:
            data = json.loads(body)
            return list(data.get("data", [])) if isinstance(data, dict) else []
        except json.JSONDecodeError as exc:
            raise UltronError("Malformed /v1/models response") from exc

    def default_model(self) -> str:
        if self._model:
            return self._model
        models = self.models()
        if not models:
            raise UltronError(
                "No models available. Pull one (e.g. `ollama pull qwen3.5:2b`) "
                "and run `ultron doctor`."
            )
        first = models[0]
        self._model = first.get("id") or first.get("name") or "default"
        return self._model

    def chat(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        stream: bool = False,
    ) -> str | Iterator[str]:
        payload: dict[str, Any] = {
            "model": model or self.default_model(),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if stream:
            payload["stream"] = True
            return self._stream_chat(payload)
        payload["stream"] = False
        _, body = self._request("POST", "/v1/chat/completions", payload)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise UltronError("Malformed chat completion response") from exc
        if isinstance(data, dict) and "error" in data:
            raise UltronError(str(data["error"]))
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise UltronError("Unexpected chat completion shape") from exc

    def _stream_chat(self, payload: dict[str, Any]) -> Iterator[str]:
        url = f"{self.base_url}/v1/chat/completions"
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), method="POST"
        )
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "text/event-stream")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    choices = obj.get("choices") if isinstance(obj, dict) else None
                    if not choices:
                        continue
                    delta = choices[0].get("delta") if isinstance(choices[0], dict) else {}
                    content = delta.get("content") if isinstance(delta, dict) else None
                    if content:
                        yield content
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise UltronError(f"HTTP {exc.code} while streaming: {body[:400]}") from exc
        except urllib.error.URLError as exc:
            raise UltronError(f"Cannot reach Ultron at {url}: {exc.reason}") from exc
''',

    # ------------------------------------------------------------------
    "sprite/backend.py": r'''from __future__ import annotations

import os
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path

from .client import UltronClient, UltronError
from .config import SPRITE_HOME, SpriteConfig


class UltronNotFound(RuntimeError):
    """`ultron` CLI or OpenUltron checkout could not be located."""


def venv_python(root: Path) -> Path | None:
    for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
        candidate = root / rel
        if candidate.exists():
            return candidate
    return None


def find_repo() -> Path | None:
    env = os.environ.get("SPRITE_ULTRON_REPO")
    if env:
        p = Path(env).expanduser()
        if p.exists():
            return p

    cwd = Path.cwd().resolve()
    for base in (cwd, *cwd.parents):
        for name in ("OpenUltron", "openultron"):
            candidate = base / name
            if (candidate / "pyproject.toml").exists():
                return candidate
        pyproject = base / "pyproject.toml"
        if pyproject.exists():
            try:
                if "openjarvis" in pyproject.read_text(errors="ignore").lower():
                    return base
            except OSError:
                pass
    return None


def ultron_argv(cfg: SpriteConfig, repo: Path | None = None) -> list[str]:
    override = cfg.ultron_cmd or os.environ.get("SPRITE_ULTRON_CMD")
    if override:
        return shlex.split(override, posix=(os.name != "nt"))

    resolved = repo or find_repo()
    if resolved:
        python = venv_python(resolved)
        if python:
            return [str(python), "-m", "ultron.cli"]

    executable = shutil.which("ultron")
    if executable:
        return [executable]

    for base in (Path.cwd(), Path.cwd().parent):
        python = venv_python(base)
        if python:
            return [str(python), "-m", "ultron.cli"]

    raise UltronNotFound(
        "OpenUltron not found. Clone and install:\n"
        "  git clone https://github.com/codeWithNitish01/OpenUltron.git\n"
        "  cd OpenUltron && uv sync --extra server --extra voice --extra desktop\n"
        "Then set SPRITE_ULTRON_REPO or pass --repo."
    )


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, timeout=3,
            )
            return str(pid) in (out.stdout or "")
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class Backend:
    def __init__(self, cfg: SpriteConfig, repo: Path | str | None = None):
        self.cfg = cfg
        if repo is None and cfg.repo:
            repo = cfg.repo
        self.repo = Path(repo).expanduser() if repo else find_repo()
        self.pid_file = SPRITE_HOME / "backend.pid"
        self.log_path = SPRITE_HOME / "logs" / "ultron-backend.log"

    @property
    def pid(self) -> int | None:
        try:
            return int(self.pid_file.read_text().strip())
        except (OSError, ValueError):
            return None

    def is_running(self) -> bool:
        pid = self.pid
        return pid is not None and _pid_alive(pid)

    def is_healthy(self) -> bool:
        try:
            UltronClient(self.cfg.base_url, timeout=3.0).health()
            return True
        except UltronError:
            return False

    def argv(self) -> list[str]:
        return [
            *ultron_argv(self.cfg, self.repo),
            "serve",
            "--host", self.cfg.host,
            "--port", str(self.cfg.port),
        ]

    def start(self) -> subprocess.Popen[bytes]:
        argv = self.argv()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        kwargs: dict = {}
        if os.name == "nt":
            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            )
        else:
            kwargs["start_new_session"] = True

        with self.log_path.open("ab") as log:
            proc = subprocess.Popen(
                argv,
                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                **kwargs,
            )
        self.pid_file.parent.mkdir(parents=True, exist_ok=True)
        self.pid_file.write_text(str(proc.pid))
        return proc

    def ensure_running(self, wait: bool = True, timeout: float = 45.0) -> None:
        if self.is_running() and self.is_healthy():
            return
        if self.is_running() and not self.is_healthy():
            self.stop()
        self.start()
        if wait:
            self.wait_until_healthy(timeout)

    def stop(self) -> bool:
        pid = self.pid
        if pid is None:
            return False
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                )
            else:
                os.kill(pid, signal.SIGTERM)
                time.sleep(0.4)
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        except OSError:
            pass
        finally:
            try:
                self.pid_file.unlink()
            except FileNotFoundError:
                pass
        return True

    def wait_until_healthy(self, timeout: float = 45.0) -> None:
        client = UltronClient(self.cfg.base_url, timeout=3.0)
        deadline = time.time() + timeout
        last: Exception | None = None
        while time.time() < deadline:
            try:
                client.health()
                return
            except UltronError as exc:
                last = exc
                time.sleep(0.5)
        raise UltronError(
            f"Backend did not become healthy within {timeout:.0f}s: {last}"
        )

    def run_foreground(self) -> int:
        argv = self.argv()
        print("Running:", " ".join(argv))
        return subprocess.call(argv)

    def start_desktop(self) -> subprocess.Popen[bytes]:
        if os.name == "nt" and self.repo:
            python = venv_python(self.repo)
            if python is not None:
                pythonw = python.with_name("pythonw.exe")
                executable = pythonw if pythonw.exists() else python
                argv = [str(executable), "-m", "ultron.ultron_desktop", "--open"]
                return subprocess.Popen(
                    argv,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                )
        argv = [*ultron_argv(self.cfg, self.repo), "gui"]
        kwargs: dict = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen(argv, **kwargs)

    def tail_log(self, lines: int = 40) -> str:
        if not self.log_path.exists():
            return "(no log yet)"
        text = self.log_path.read_text(errors="replace").splitlines()
        return "\n".join(text[-lines:])
''',

    # ------------------------------------------------------------------
    "sprite/memory.py": r'''from __future__ import annotations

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
''',

    # ------------------------------------------------------------------
    "sprite/gui.py": r'''from __future__ import annotations

import json
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from . import __version__
from . import memory as memory_mod
from .backend import Backend
from .client import UltronClient, UltronError
from .config import SpriteConfig
from .security import redact


class SpriteGUI:
    def __init__(self, root: tk.Tk, cfg: SpriteConfig, repo=None):
        self.root = root
        self.cfg = cfg
        self.client = UltronClient(cfg.base_url, cfg.timeout)
        self.backend = Backend(cfg, repo)
        self.history: list[dict[str, str]] = []
        self.busy = False

        self.root.title(f"SPRITE v2 — Spider Protocol {__version__}")
        self.root.geometry("1020x720")
        self.root.minsize(780, 540)

        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True)

        self.chat_frame = ttk.Frame(self.notebook, padding=8)
        self.desktop_frame = ttk.Frame(self.notebook, padding=8)
        self.memory_frame = ttk.Frame(self.notebook, padding=8)
        self.system_frame = ttk.Frame(self.notebook, padding=8)

        self.notebook.add(self.chat_frame, text="Chat")
        self.notebook.add(self.desktop_frame, text="Desktop")
        self.notebook.add(self.memory_frame, text="Memory")
        self.notebook.add(self.system_frame, text="System")

        self._build_chat()
        self._build_desktop()
        self._build_memory()
        self._build_system()
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)

    # -- chat ------------------------------------------------------------
    def _build_chat(self) -> None:
        self.transcript = tk.Text(self.chat_frame, wrap="word", state="disabled", height=20)
        self.transcript.pack(fill="both", expand=True)
        for tag, color in (("you", "#1f6feb"), ("sprite", "#238636"),
                           ("error", "#cf222e"), ("system", "#8b949e")):
            self.transcript.tag_configure(tag, foreground=color)

        bar = ttk.Frame(self.chat_frame)
        bar.pack(fill="x", pady=(8, 0))
        self.entry = ttk.Entry(bar)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", self.send)
        self.send_btn = ttk.Button(bar, text="Send", command=self.send)
        self.send_btn.pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Voice", command=self.launch_voice).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Clear", command=self.clear_chat).pack(side="left", padx=(6, 0))

    def append(self, role: str, text: str) -> None:
        self.transcript.config(state="normal")
        self.transcript.insert("end", f"{role}: ", role)
        self.transcript.insert("end", f"{text}\n\n")
        self.transcript.see("end")
        self.transcript.config(state="disabled")

    def clear_chat(self) -> None:
        self.history.clear()
        self.transcript.config(state="normal")
        self.transcript.delete("1.0", "end")
        self.transcript.config(state="disabled")

    def send(self, _event=None) -> None:
        text = self.entry.get().strip()
        if not text or self.busy:
            return
        self.entry.delete(0, "end")
        self.append("you", text)

        clean, findings = redact(text, self.cfg.redact)
        if findings:
            self.append("system", "redacted: " + ", ".join(sorted(set(findings))))
        self.history.append({"role": "user", "content": clean})

        self.busy = True
        self.send_btn.config(state="disabled")
        threading.Thread(target=self._chat_worker, daemon=True).start()

    def _chat_worker(self) -> None:
        try:
            out = self.client.chat(self.history, model=self.cfg.model or None)
            assert isinstance(out, str)
            out, _ = redact(out, self.cfg.redact)
            self.history.append({"role": "assistant", "content": out})
            self.root.after(0, lambda t=out: self.append("sprite", t))
        except UltronError as exc:
            self.root.after(0, lambda e=str(exc): self.append("error", e))
        finally:
            self.root.after(0, self._chat_done)

    def _chat_done(self) -> None:
        self.busy = False
        self.send_btn.config(state="normal")

    def launch_voice(self) -> None:
        def worker() -> None:
            try:
                self.backend.ensure_running(wait=True)
                self.backend.start_desktop()
                self.root.after(0, lambda: self.append("system", "Voice layer launched."))
            except Exception as exc:
                self.root.after(0, lambda e=str(exc): self.append("error", e))

        threading.Thread(target=worker, daemon=True).start()

    # -- desktop ---------------------------------------------------------
    def _build_desktop(self) -> None:
        bar = ttk.Frame(self.desktop_frame)
        bar.pack(fill="x")
        self.desktop_entry = ttk.Entry(bar)
        self.desktop_entry.pack(side="left", fill="x", expand=True)
        self.desktop_entry.bind("<Return>", lambda _e: self._run_desktop())
        ttk.Button(bar, text="Run", command=self._run_desktop).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="List windows", command=self._list_windows).pack(side="left", padx=(6, 0))

        self.desktop_out = tk.Text(self.desktop_frame, wrap="word", height=20, state="disabled")
        self.desktop_out.pack(fill="both", expand=True, pady=(8, 0))

    def _desktop_append(self, text: str) -> None:
        self.desktop_out.config(state="normal")
        self.desktop_out.insert("end", text.rstrip() + "\n")
        self.desktop_out.see("end")
        self.desktop_out.config(state="disabled")

    def _run_desktop(self) -> None:
        task = self.desktop_entry.get().strip()
        if not task:
            return
        self.desktop_entry.delete(0, "end")
        self._desktop_append(f"> {task}")

        def worker() -> None:
            try:
                from sprite.desktop.planner import plan_from_text
                from sprite.desktop.executor import execute
                actions = plan_from_text(task, self.client)
                if not actions:
                    self.root.after(0, lambda: self._desktop_append("no actions planned"))
                    return
                for action in actions:
                    self.root.after(0, lambda a=action: self._desktop_append(
                        f"→ {a.kind} {a.params}"))
                    result = execute(action)
                    self.root.after(0, lambda r=result: self._desktop_append(
                        f"  {'OK' if r.ok else 'FAIL'}: {r.detail}"))
            except Exception as exc:
                self.root.after(0, lambda e=str(exc): self._desktop_append(f"error: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def _list_windows(self) -> None:
        try:
            from sprite.desktop.windows_uia import list_windows
            wins = list_windows()
            if not wins:
                self._desktop_append("(no windows — pywinauto unavailable?)")
                return
            for w in wins:
                self._desktop_append(f"{w['title']}  [{w['class_name']}]  {w['rect']}")
        except Exception as exc:
            self._desktop_append(f"error: {exc}")

    # -- memory ----------------------------------------------------------
    def _build_memory(self) -> None:
        top = ttk.Frame(self.memory_frame)
        top.pack(fill="x")
        self.mem_path = ttk.Entry(top)
        self.mem_path.pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="Browse", command=self._browse_memory).pack(side="left", padx=(6, 0))
        ttk.Button(top, text="Index", command=self._index_memory).pack(side="left", padx=(6, 0))

        mid = ttk.Frame(self.memory_frame)
        mid.pack(fill="x", pady=(8, 0))
        self.mem_query = ttk.Entry(mid)
        self.mem_query.pack(side="left", fill="x", expand=True)
        self.mem_query.bind("<Return>", lambda _e: self._search_memory())
        ttk.Button(mid, text="Search", command=self._search_memory).pack(side="left", padx=(6, 0))

        self.mem_out = tk.Text(self.memory_frame, wrap="word", height=18, state="disabled")
        self.mem_out.pack(fill="both", expand=True, pady=(8, 0))

    def _browse_memory(self) -> None:
        path = filedialog.askopenfilename(title="Choose a document to index")
        if path:
            self.mem_path.delete(0, "end")
            self.mem_path.insert(0, path)

    def _index_memory(self) -> None:
        path = self.mem_path.get().strip()
        if not path:
            return
        self._mem_append(f"indexing {path} ...\n")

        def worker() -> None:
            try:
                cp = memory_mod.index_path(self.cfg, self.backend.repo, path)
                text = (cp.stdout or "") + (cp.stderr or "")
            except Exception as exc:
                text = f"error: {exc}"
            self.root.after(0, lambda t=text: self._mem_append(t))

        threading.Thread(target=worker, daemon=True).start()

    def _search_memory(self) -> None:
        query = self.mem_query.get().strip()
        if not query:
            return

        def worker() -> None:
            try:
                cp = memory_mod.search(self.cfg, self.backend.repo, query)
                text = (cp.stdout or "") + (cp.stderr or "")
            except Exception as exc:
                text = f"error: {exc}"
            self.root.after(0, lambda t=text: self._mem_append(t))

        threading.Thread(target=worker, daemon=True).start()

    def _mem_append(self, text: str) -> None:
        self.mem_out.config(state="normal")
        self.mem_out.insert("end", text.rstrip() + "\n")
        self.mem_out.see("end")
        self.mem_out.config(state="disabled")

    # -- system ----------------------------------------------------------
    def _build_system(self) -> None:
        bar = ttk.Frame(self.system_frame)
        bar.pack(fill="x")
        ttk.Button(bar, text="Start backend", command=self.start_backend).pack(side="left")
        ttk.Button(bar, text="Stop backend", command=self.stop_backend).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Check health", command=self.check_health).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Open HUD", command=self.open_hud).pack(side="left", padx=(6, 0))

        self.sys_out = tk.Text(self.system_frame, wrap="word", height=20, state="disabled")
        self.sys_out.pack(fill="both", expand=True, pady=(8, 0))
        self._sys_append(
            f"base_url: {self.cfg.base_url}\n"
            f"repo: {self.backend.repo or '(auto-detect)'}\n"
            f"log: {self.backend.log_path}\n"
        )

    def _sys_append(self, text: str) -> None:
        self.sys_out.config(state="normal")
        self.sys_out.insert("end", text.rstrip() + "\n")
        self.sys_out.see("end")
        self.sys_out.config(state="disabled")

    def start_backend(self) -> None:
        def worker() -> None:
            try:
                self.backend.ensure_running(wait=True)
                self.root.after(0, lambda: self._sys_append("backend healthy"))
            except Exception as exc:
                self.root.after(0, lambda e=str(exc): self._sys_append(f"error: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def stop_backend(self) -> None:
        stopped = self.backend.stop()
        self._sys_append("stopped" if stopped else "no backend PID found")

    def check_health(self) -> None:
        def worker() -> None:
            try:
                health = self.client.health()
                text = json.dumps(health, indent=2)
            except UltronError as exc:
                text = f"down: {exc}"
            self.root.after(0, lambda t=text: self._sys_append(t))

        threading.Thread(target=worker, daemon=True).start()

    def open_hud(self) -> None:
        import webbrowser
        webbrowser.open("http://localhost:5173/ultron")


def run_gui(cfg: SpriteConfig, repo=None) -> None:
    root = tk.Tk()
    SpriteGUI(root, cfg, repo)
    root.mainloop()
''',

    # ------------------------------------------------------------------
    "sprite/desktop/__init__.py": r'''"""Skydive-style desktop control layer (Windows UIA + pyautogui fallback)."""
from .actions import Action, ActionResult
from .safety import is_blocked, needs_confirmation

__all__ = ["Action", "ActionResult", "is_blocked", "needs_confirmation"]
''',

    # ------------------------------------------------------------------
    "sprite/desktop/actions.py": r'''from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Action:
    kind: str
    params: dict[str, Any] = field(default_factory=dict)
    description: str = ""


@dataclass
class ActionResult:
    action: Action
    ok: bool
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
''',

    # ------------------------------------------------------------------
    "sprite/desktop/safety.py": r'''from __future__ import annotations
import re
from .actions import Action

BLOCKED_KINDS = {"shutdown", "format_disk", "registry_edit", "delete_recycle"}
BLOCKED_TEXT_PATTERNS = (
    r"shutdown\s+/[sr]", r"format\s+[a-z]:", r"reg\s+delete",
    r"del\s+/[sqf]", r"rmdir\s+/s", r"remove-item\s+-recurse",
)


def is_blocked(action: Action) -> tuple[bool, str]:
    if action.kind in BLOCKED_KINDS:
        return True, f"blocked action kind: {action.kind}"
    blob = f"{action.kind} {action.params}"
    for pat in BLOCKED_TEXT_PATTERNS:
        if re.search(pat, blob, re.I):
            return True, f"blocked pattern: {pat}"
    return False, ""


def needs_confirmation(action: Action) -> bool:
    return action.kind in {"click", "hotkey", "open_app", "type"}
''',

    # ------------------------------------------------------------------
    "sprite/desktop/windows_uia.py": r'''from __future__ import annotations
from pywinauto import Desktop


def list_windows() -> list[dict]:
    out = []
    try:
        wins = Desktop(backend="uia").windows()
    except Exception:
        return out
    for win in wins:
        try:
            rect = win.rectangle()
            out.append({
                "title": win.window_text(),
                "class_name": win.class_name(),
                "rect": (rect.left, rect.top, rect.right, rect.bottom),
            })
        except Exception:
            continue
    return out


def find_window(title: str):
    try:
        return Desktop(backend="uia").window(title=title).wrapper_object()
    except Exception:
        return None


def find_control(window_title: str, *, name: str | None = None,
                 control_type: str | None = None, auto_id: str | None = None):
    win = find_window(window_title)
    if win is None:
        return None
    specs: dict = {}
    if name:
        specs["title"] = name
    if control_type:
        specs["control_type"] = control_type
    if auto_id:
        specs["auto_id"] = auto_id
    if not specs:
        return None
    try:
        return win.child_window(**specs).wrapper_object()
    except Exception:
        return None


def click_control(window_title: str, name: str,
                  control_type: str = "Button") -> bool:
    ctrl = find_control(window_title, name=name, control_type=control_type)
    if ctrl is None:
        return False
    try:
        ctrl.click_input()
        return True
    except Exception:
        return False
''',

    # ------------------------------------------------------------------
    "sprite/desktop/input_sim.py": r'''from __future__ import annotations
import pyautogui

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.15


def click_xy(x: int, y: int) -> bool:
    try:
        pyautogui.click(x, y)
        return True
    except Exception:
        return False


def type_text(text: str, interval: float = 0.02) -> bool:
    try:
        pyautogui.write(text, interval=interval)
        return True
    except Exception:
        return False


def hotkey(*keys: str) -> bool:
    try:
        pyautogui.hotkey(*keys)
        return True
    except Exception:
        return False


def scroll(amount: int) -> bool:
    try:
        pyautogui.scroll(amount)
        return True
    except Exception:
        return False


def screenshot(path: str | None = None) -> str:
    img = pyautogui.screenshot()
    if path:
        img.save(path)
    return path or "(in-memory screenshot)"
''',

    # ------------------------------------------------------------------
    "sprite/desktop/planner.py": r'''from __future__ import annotations
import json
import re
from typing import Any
from ..client import UltronClient, UltronError
from .actions import Action

SYSTEM = """You are a Windows desktop action planner.
Return ONLY a JSON array of actions. Each action:
{"kind": "open_app|click|type|hotkey|scroll|screenshot|find_window",
 "params": {...}, "description": "..."}
Rules:
- Prefer clicking by window title + control name (UIA), not coordinates.
- If unsure of a coordinate, omit the action.
- Never invent window titles; use names from the user's request.
"""


def plan_from_text(text: str, client: UltronClient) -> list[Action]:
    try:
        raw = client.chat(
            [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": text},
            ],
            temperature=0.1,
            max_tokens=512,
        )
        assert isinstance(raw, str)
        data = _extract_json(raw)
        return [Action(**a) for a in data
                if isinstance(a, dict) and "kind" in a]
    except (UltronError, ValueError, TypeError, KeyError):
        return _fallback_plan(text)


def _extract_json(text: str) -> Any:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("no JSON array found")
    return json.loads(text[start:end + 1])


def _fallback_plan(text: str) -> list[Action]:
    t = text.lower()
    if "打开" in t or "open " in t:
        m = re.search(r"(?:打开|open)\s*([A-Za-z0-9\u4e00-\u9fff ._-]+)",
                      text, re.I)
        if m:
            return [Action("open_app", {"target": m.group(1).strip()}, "open app")]
    if "截图" in t or "screenshot" in t:
        return [Action("screenshot", {}, "take screenshot")]
    if "输入" in t or "type " in t:
        m = re.search(r"(?:输入|type)\s*[:：]?\s*(.+)", text, re.I)
        if m:
            return [Action("type", {"text": m.group(1).strip()}, "type text")]
    return []
''',

    # ------------------------------------------------------------------
    "sprite/desktop/executor.py": r'''from __future__ import annotations
import subprocess
import time
from .actions import Action, ActionResult
from .safety import is_blocked

try:
    from . import windows_uia
    _uia_error = ""
except Exception as exc:
    windows_uia = None
    _uia_error = str(exc)

try:
    from . import input_sim
    _sim_error = ""
except Exception as exc:
    input_sim = None
    _sim_error = str(exc)


def _missing() -> str:
    parts = []
    if windows_uia is None:
        parts.append(f"UIA unavailable: {_uia_error}")
    if input_sim is None:
        parts.append(f"input sim unavailable: {_sim_error}")
    return "; ".join(parts)


def execute(action: Action) -> ActionResult:
    blocked, reason = is_blocked(action)
    if blocked:
        return ActionResult(action, False, reason)

    try:
        if action.kind == "open_app":
            target = str(action.params.get("target", "")).strip()
            if not target:
                return ActionResult(action, False, "missing target")
            subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
            time.sleep(1.2)
            return ActionResult(action, True, f"launched {target}")

        if action.kind == "click":
            win = action.params.get("window", "")
            name = action.params.get("name", "")
            ctype = action.params.get("control_type", "Button")
            if win and name and windows_uia is not None:
                try:
                    if windows_uia.click_control(win, name, ctype):
                        return ActionResult(action, True, f"UIA click {win}/{name}")
                except Exception:
                    pass
            x, y = action.params.get("x"), action.params.get("y")
            if x is not None and y is not None and input_sim is not None:
                try:
                    if input_sim.click_xy(int(x), int(y)):
                        return ActionResult(action, True, f"coordinate click ({x},{y})")
                except Exception:
                    pass
            return ActionResult(action, False,
                                f"click failed: {_missing() or 'no match'}")

        if action.kind == "type":
            if input_sim is None:
                return ActionResult(action, False, _missing())
            ok = input_sim.type_text(str(action.params.get("text", "")))
            return ActionResult(action, ok, "typed" if ok else "type failed")

        if action.kind == "hotkey":
            if input_sim is None:
                return ActionResult(action, False, _missing())
            keys = action.params.get("keys", [])
            ok = input_sim.hotkey(*keys) if keys else False
            return ActionResult(action, ok, f"hotkey {keys}")

        if action.kind == "scroll":
            if input_sim is None:
                return ActionResult(action, False, _missing())
            ok = input_sim.scroll(int(action.params.get("amount", -3)))
            return ActionResult(action, ok, "scrolled")

        if action.kind == "screenshot":
            if input_sim is None:
                return ActionResult(action, False, _missing())
            path = input_sim.screenshot(action.params.get("path"))
            return ActionResult(action, True, f"screenshot {path}")

        if action.kind == "find_window":
            if windows_uia is None:
                return ActionResult(action, False, _missing())
            wins = windows_uia.list_windows()
            return ActionResult(action, bool(wins), extra={"windows": wins})

        return ActionResult(action, False, f"unknown kind: {action.kind}")
    except Exception as exc:
        return ActionResult(action, False, f"exception: {exc}")
''',

    # ------------------------------------------------------------------
    "sprite_app.py": r'''#!/usr/bin/env python3
"""SPRITE v2 — Spider Protocol CLI."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import webbrowser
from dataclasses import asdict
from pathlib import Path

from sprite import __version__
from sprite import memory as memory_mod
from sprite.backend import Backend, UltronNotFound, ultron_argv
from sprite.client import UltronClient, UltronError
from sprite.config import CONFIG_PATH, SpriteConfig, load_config
from sprite.security import redact

RESET = "\033[0m" if sys.stdout.isatty() else ""
BOLD = "\033[1m" if sys.stdout.isatty() else ""


def eprint(*args, **kwargs) -> None:
    print(*args, file=sys.stderr, **kwargs)


def resolve_repo(args, cfg: SpriteConfig) -> Path | None:
    repo = getattr(args, "repo", None)
    if repo:
        return Path(repo).expanduser()
    if cfg.repo:
        return Path(cfg.repo).expanduser()
    return None


def ensure_backend(client: UltronClient, cfg: SpriteConfig, repo) -> bool:
    try:
        client.health()
        return True
    except UltronError:
        pass
    try:
        Backend(cfg, repo).ensure_running(wait=True)
        return True
    except (UltronNotFound, UltronError, OSError) as exc:
        eprint(f"error: cannot start backend: {exc}")
        return False


def cmd_chat(args, cfg: SpriteConfig) -> int:
    repo = resolve_repo(args, cfg)
    client = UltronClient(cfg.base_url, cfg.timeout)
    model = args.model or cfg.model or None
    do_redact = cfg.redact and not args.no_redact

    prompt = " ".join(args.prompt).strip() if args.prompt else ""
    if not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read().strip()

    if not prompt:
        return repl(client, cfg, repo, model, args.system, do_redact)

    if not ensure_backend(client, cfg, repo):
        return 2

    messages: list[dict[str, str]] = []
    if args.system:
        messages.append({"role": "system", "content": args.system})

    clean, findings = redact(prompt, do_redact)
    if findings:
        eprint(f"[security] redacted: {', '.join(sorted(set(findings)))}")
    messages.append({"role": "user", "content": clean})

    try:
        if args.stream:
            for chunk in client.chat(
                messages, model=model, temperature=args.temperature,
                max_tokens=args.max_tokens, stream=True,
            ):
                sys.stdout.write(chunk)
                sys.stdout.flush()
            sys.stdout.write("\n")
        else:
            out = client.chat(
                messages, model=model, temperature=args.temperature,
                max_tokens=args.max_tokens,
            )
            assert isinstance(out, str)
            out, _ = redact(out, do_redact)
            if args.json:
                print(json.dumps({"content": out}, ensure_ascii=False))
            else:
                print(out)
    except UltronError as exc:
        eprint(f"error: {exc}")
        return 1
    return 0


def repl(client: UltronClient, cfg: SpriteConfig, repo, model: str | None,
         system: str | None, do_redact: bool) -> int:
    if not ensure_backend(client, cfg, repo):
        return 2

    history: list[dict[str, str]] = []
    if system:
        history.append({"role": "system", "content": system})

    print(f"{BOLD}Sprite v{__version__}{RESET} — model: {model or '(auto)'} — type /help")
    while True:
        try:
            line = input(f"{BOLD}sprite>{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line in ("/exit", "/quit"):
            break
        if line == "/help":
            print("/exit  /clear  /model [name]  /history")
            continue
        if line == "/clear":
            history = [m for m in history if m["role"] == "system"]
            print("(history cleared)")
            continue
        if line.startswith("/model"):
            parts = line.split(maxsplit=1)
            model = parts[1].strip() if len(parts) > 1 else None
            print("model:", model or "(auto)")
            continue
        if line == "/history":
            for m in history:
                print(f"{m['role']}: {m['content'][:200]}")
            continue

        clean, findings = redact(line, do_redact)
        if findings:
            eprint(f"[security] redacted: {', '.join(sorted(set(findings)))}")
        history.append({"role": "user", "content": clean})

        try:
            out = client.chat(history, model=model)
            assert isinstance(out, str)
            out, _ = redact(out, do_redact)
            history.append({"role": "assistant", "content": out})
            print(out)
        except UltronError as exc:
            eprint(f"error: {exc}")
    return 0


def cmd_backend(args, cfg: SpriteConfig) -> int:
    backend = Backend(cfg, resolve_repo(args, cfg))
    action = args.action

    if action == "start":
        try:
            backend.ensure_running(wait=not args.detach, timeout=args.timeout)
        except UltronNotFound as exc:
            eprint(str(exc))
            return 2
        except (UltronError, OSError) as exc:
            eprint(f"error: {exc}")
            return 1
        if args.detach:
            print(f"Backend launched. Log: {backend.log_path}")
        else:
            print(f"Backend healthy at {cfg.base_url}")
        return 0

    if action == "stop":
        print("Stopped." if backend.stop() else "No backend PID found.")
        return 0

    if action == "status":
        print(f"running: {backend.is_running()}")
        print(f"healthy: {backend.is_healthy()}")
        print(f"base_url: {cfg.base_url}")
        return 0 if backend.is_healthy() else 1

    if action == "wait":
        try:
            backend.wait_until_healthy(args.timeout)
        except UltronError as exc:
            eprint(f"error: {exc}")
            return 1
        print(f"Backend healthy at {cfg.base_url}")
        return 0

    if action == "logs":
        print(backend.tail_log(args.lines))
        return 0
    return 1


def cmd_serve(args, cfg: SpriteConfig) -> int:
    backend = Backend(cfg, resolve_repo(args, cfg))
    try:
        return backend.run_foreground()
    except UltronNotFound as exc:
        eprint(str(exc))
        return 2


def cmd_voice(args, cfg: SpriteConfig) -> int:
    backend = Backend(cfg, resolve_repo(args, cfg))
    try:
        backend.ensure_running(wait=True)
        backend.start_desktop()
    except (UltronNotFound, UltronError, OSError) as exc:
        eprint(f"error: {exc}")
        return 1
    print("Voice layer launched (orb + HUD).")
    return 0


def cmd_hud(args, cfg: SpriteConfig) -> int:
    url = getattr(args, "url", None) or "http://localhost:5173/ultron"
    print(f"Opening {url}")
    webbrowser.open(url)
    return 0


def cmd_gui(args, cfg: SpriteConfig) -> int:
    try:
        import tkinter as tk
        from sprite.gui import SpriteGUI
    except Exception as exc:
        eprint(f"Tkinter unavailable ({exc}); opening browser HUD instead.")
        return cmd_hud(args, cfg)

    try:
        root = tk.Tk()
    except Exception as exc:
        eprint(f"No display available ({exc}); opening browser HUD instead.")
        return cmd_hud(args, cfg)

    SpriteGUI(root, cfg, resolve_repo(args, cfg))
    root.mainloop()
    return 0


def cmd_desktop(args, cfg: SpriteConfig) -> int:
    from sprite.desktop.executor import execute
    from sprite.desktop.planner import plan_from_text
    from sprite.desktop.safety import needs_confirmation

    text = args.task or " ".join(args.prompt)
    if not text:
        eprint('usage: sprite desktop "open Notepad and type hello"')
        return 2

    client = UltronClient(cfg.base_url, cfg.timeout)
    if not ensure_backend(client, cfg, resolve_repo(args, cfg)):
        return 2

    actions = plan_from_text(text, client)
    if not actions:
        print("No desktop actions planned.")
        return 1

    for action in actions:
        print(f"→ {action.kind} {action.params}")
        if needs_confirmation(action) and not args.yes:
            try:
                answer = input("  execute? [y/N] ")
            except EOFError:
                answer = "n"
            if answer.lower() != "y":
                print("  skipped")
                continue
        result = execute(action)
        print(f"  {'OK' if result.ok else 'FAIL'}: {result.detail}")
        if not result.ok and args.stop_on_error:
            return 1
    return 0


def cmd_memory(args, cfg: SpriteConfig) -> int:
    repo = resolve_repo(args, cfg)
    action = args.memory_action
    try:
        if action == "index":
            cp = memory_mod.index_path(cfg, repo, args.path,
                                       args.chunk_size, args.chunk_overlap)
        elif action == "search":
            cp = memory_mod.search(cfg, repo, args.query, args.k)
        else:
            memory_mod.status()
            return 0
    except UltronNotFound as exc:
        eprint(str(exc))
        return 2
    except subprocess.TimeoutExpired:
        eprint("error: memory command timed out")
        return 1

    if cp.stdout:
        print(cp.stdout.rstrip())
    if cp.stderr:
        eprint(cp.stderr.rstrip())
    return cp.returncode


def cmd_doctor(args, cfg: SpriteConfig) -> int:
    print(f"Sprite {__version__}")
    state = "exists" if CONFIG_PATH.exists() else "defaults"
    print(f"config: {CONFIG_PATH} ({state})")
    print(f"base_url: {cfg.base_url}")

    repo = resolve_repo(args, cfg)
    backend = Backend(cfg, repo)
    try:
        print("ultron argv:", " ".join(ultron_argv(cfg, repo)))
    except UltronNotFound as exc:
        print(f"ultron: {exc}")

    try:
        health = UltronClient(cfg.base_url, 5.0).health()
        print("health:", health)
    except UltronError as exc:
        print(f"health: down — {exc}")

    print("backend pid:", backend.pid if backend.is_running() else "(none)")
    print("log:", backend.log_path)

    if args.ultron:
        try:
            return subprocess.call([*ultron_argv(cfg, repo), "doctor"])
        except UltronNotFound as exc:
            eprint(str(exc))
            return 2
    return 0


def cmd_config(args, cfg: SpriteConfig) -> int:
    if args.config_action == "path":
        print(CONFIG_PATH)
        return 0
    print(json.dumps(asdict(cfg), indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sprite",
        description="SPRITE v2 — Spider Protocol. Local-first voice OS agent.",
    )
    parser.add_argument("--version", action="version",
                        version=f"sprite {__version__}")
    parser.add_argument("--config", help="path to sprite.toml")
    parser.add_argument("--repo", help="path to the OpenUltron checkout")

    sub = parser.add_subparsers(dest="command")

    chat = sub.add_parser("chat", aliases=["ask"])
    chat.add_argument("prompt", nargs="*")
    chat.add_argument("--model")
    chat.add_argument("--system")
    chat.add_argument("--temperature", type=float, default=0.7)
    chat.add_argument("--max-tokens", type=int, default=1024)
    chat.add_argument("--stream", action="store_true")
    chat.add_argument("--no-redact", action="store_true")
    chat.add_argument("--json", action="store_true")

    sub.add_parser("serve", help="run `ultron serve` in the foreground")

    backend = sub.add_parser("backend")
    backend.add_argument("action", choices=["start", "stop", "status", "wait", "logs"])
    backend.add_argument("--detach", action="store_true")
    backend.add_argument("--timeout", type=float, default=45.0)
    backend.add_argument("--lines", type=int, default=40)

    sub.add_parser("voice", help="launch the OpenUltron orb + HUD")
    sub.add_parser("gui", help="launch the Tkinter Sprite GUI")
    hud = sub.add_parser("hud")
    hud.add_argument("--url")

    desk = sub.add_parser("desktop", help="plan and execute desktop actions")
    desk.add_argument("prompt", nargs="*")
    desk.add_argument("--task")
    desk.add_argument("--yes", action="store_true")
    desk.add_argument("--stop-on-error", action="store_true")

    mem = sub.add_parser("memory")
    mem_sub = mem.add_subparsers(dest="memory_action", required=True)
    mi = mem_sub.add_parser("index")
    mi.add_argument("path")
    mi.add_argument("--chunk-size", type=int)
    mi.add_argument("--chunk-overlap", type=int)
    ms = mem_sub.add_parser("search")
    ms.add_argument("query")
    ms.add_argument("-k", type=int)
    mem_sub.add_parser("status")

    doctor = sub.add_parser("doctor")
    doctor.add_argument("--ultron", action="store_true")

    config = sub.add_parser("config")
    config.add_argument("config_action", choices=["show", "path"])

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config).expanduser() if args.config else None)

    if args.command in (None, "gui"):
        return cmd_gui(args, cfg)

    handlers = {
        "chat": cmd_chat, "ask": cmd_chat,
        "serve": cmd_serve, "backend": cmd_backend,
        "voice": cmd_voice, "gui": cmd_gui, "hud": cmd_hud,
        "desktop": cmd_desktop,
        "memory": cmd_memory, "doctor": cmd_doctor, "config": cmd_config,
    }
    handler = handlers.get(args.command)
    if handler is None:
        parser.print_help()
        return 2

    try:
        return handler(args, cfg)
    except UltronError as exc:
        eprint(f"error: {exc}")
        return 1
    except KeyboardInterrupt:
        print()
        return 130


if __name__ == "__main__":
    sys.exit(main())
''',

    # ------------------------------------------------------------------
    "SpriteOS.cmd": r'''@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

if not defined SPRITE_ULTRON_REPO (
  if exist "OpenUltron\.venv\Scripts\python.exe" (
    set "SPRITE_ULTRON_REPO=%CD%\OpenUltron"
  ) else if exist "..\OpenUltron\.venv\Scripts\python.exe" (
    set "SPRITE_ULTRON_REPO=%CD%\..\OpenUltron"
  )
)

echo [1/3] Starting Sprite backend...
"%PY%" sprite_app.py backend start --detach
if errorlevel 2 goto :fail

echo [2/3] Waiting for backend health...
"%PY%" sprite_app.py backend wait --timeout 60
if errorlevel 1 goto :fail

echo [3/3] Launching SPRITE v2...
"%PY%" sprite_app.py gui
if errorlevel 1 goto :fail
goto :eof

:fail
echo.
echo Backend did not start. Check the log:
echo   %USERPROFILE%\.sprite\logs\ultron-backend.log
echo.
echo Try:  "%PY%" sprite_app.py doctor
pause
''',

    # ------------------------------------------------------------------
    "tests/__init__.py": r'''''',

    # ------------------------------------------------------------------
    "tests/conftest.py": r'''import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            self._json({"data": [{"id": "fake-model"}]})
        elif self.path in ("/health", "/v1/health"):
            self._json({"status": "ok"})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length))
        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in ("Hel", "lo"):
                event = {"choices": [{"delta": {"content": piece}}]}
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        else:
            self._json({"choices": [{"message": {"content": "Hello"}}]})


@pytest.fixture()
def base_url():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()
''',

    # ------------------------------------------------------------------
    "tests/test_security.py": r'''from sprite.security import luhn_valid, redact


def test_luhn_valid_card():
    assert luhn_valid("4111 1111 1111 1111")


def test_invalid_card_not_redacted():
    text, findings = redact("Order 1234 5678 9012 3456")
    assert "CARD" not in findings


def test_card_is_redacted():
    text, findings = redact("Pay with 4111 1111 1111 1111 please")
    assert "[REDACTED:CARD]" in text
    assert "CARD" in findings
    assert "4111" not in text


def test_otp_is_redacted():
    text, findings = redact("Your OTP is 482913, do not share it.")
    assert "[REDACTED:OTP]" in text
    assert "482913" not in text


def test_secret_assignment_redacted():
    text, findings = redact("api_key=sk-abcdefghijklmnopqrstuvwxyz123456")
    assert "[REDACTED:SECRET]" in text


def test_bearer_redacted():
    text, findings = redact("Authorization: Bearer abcdefghijklmnop.qrstuv")
    assert "[REDACTED:TOKEN]" in text
    assert "BEARER" in findings


def test_disabled_redaction_passthrough():
    text, findings = redact("4111 1111 1111 1111", enabled=False)
    assert text == "4111 1111 1111 1111"
    assert findings == []
''',

    # ------------------------------------------------------------------
    "tests/test_client.py": r'''import pytest
from sprite.client import UltronClient, UltronError


def test_health(base_url):
    assert UltronClient(base_url, 5).health()["status"] == "ok"


def test_default_model(base_url):
    assert UltronClient(base_url, 5).default_model() == "fake-model"


def test_chat(base_url):
    out = UltronClient(base_url, 5).chat(
        [{"role": "user", "content": "hi"}]
    )
    assert out == "Hello"


def test_stream(base_url):
    chunks = list(UltronClient(base_url, 5).chat(
        [{"role": "user", "content": "hi"}], stream=True,
    ))
    assert "".join(chunks) == "Hello"


def test_unreachable_raises():
    with pytest.raises(UltronError):
        UltronClient("http://127.0.0.1:1", 1).health()
''',

    # ------------------------------------------------------------------
    "tests/test_desktop_safety.py": r'''from sprite.desktop.actions import Action
from sprite.desktop.safety import is_blocked, needs_confirmation


def test_blocked_kind():
    blocked, _ = is_blocked(Action("shutdown", {}))
    assert blocked


def test_blocked_pattern():
    blocked, _ = is_blocked(Action("type", {"text": "format C: /q"}))
    assert blocked


def test_blocked_delete():
    blocked, _ = is_blocked(Action("type", {"text": "del /f important.txt"}))
    assert blocked


def test_click_needs_confirmation():
    assert needs_confirmation(Action("click", {"window": "Notepad", "name": "Save"}))


def test_screenshot_does_not_need_confirmation():
    assert not needs_confirmation(Action("screenshot", {}))
''',

    # ------------------------------------------------------------------
    "tests/test_desktop_executor.py": r'''from unittest.mock import patch

from sprite.desktop.actions import Action
from sprite.desktop import executor


def test_blocked_never_executes():
    result = executor.execute(Action("shutdown", {}))
    assert not result.ok
    assert "blocked" in result.detail


def test_click_prefers_uia():
    action = Action("click", {"window": "Notepad", "name": "Save",
                              "control_type": "Button"})
    with patch.object(executor, "windows_uia") as uia:
        uia.click_control.return_value = True
        result = executor.execute(action)
    assert result.ok
    uia.click_control.assert_called_once()


def test_click_falls_back_to_coords():
    action = Action("click", {"window": "X", "name": "Y", "x": 10, "y": 20})
    with patch.object(executor, "windows_uia") as uia, \
         patch.object(executor, "input_sim") as sim:
        uia.click_control.return_value = False
        sim.click_xy.return_value = True
        result = executor.execute(action)
    assert result.ok
    sim.click_xy.assert_called_once_with(10, 20)


def test_unknown_kind():
    result = executor.execute(Action("teleport", {}))
    assert not result.ok
''',
}


def main() -> None:
    written = 0
    for rel, content in FILES.items():
        path = ROOT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        newline = "\r\n" if os.name == "nt" else "\n"
        path.write_text(content, encoding="utf-8", newline=newline)
        written += 1
        print(f"  wrote {rel}")

    print(f"\nDone: {written} files in {ROOT}")
    print("\nNext steps:")
    print(f"  cd {ROOT.name}")
    if os.name == "nt":
        print("  python -m venv .venv")
        print("  .venv\\Scripts\\activate")
        print("  pip install -e \".[desktop,dev]\"")
        print("  pytest")
    else:
        print("  python3 -m venv .venv && source .venv/bin/activate")
        print("  pip install -e \".[desktop,dev]\"")
        print("  pytest")


if __name__ == "__main__":
    main()
