from __future__ import annotations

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
