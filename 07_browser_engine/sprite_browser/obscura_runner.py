from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


@dataclass(frozen=True)
class ObscuraRunnerConfig:
    """Configuration for the isolated loopback obscura CDP sidecar."""

    binary_path: str = "obscura"
    cdp_host: str = "127.0.0.1"
    cdp_port: int = 9222
    startup_timeout_s: float = 10.0

    def __post_init__(self) -> None:
        if self.cdp_host != "127.0.0.1":
            raise ValueError("obscura CDP endpoint must bind strictly to 127.0.0.1")
        if not (1024 <= self.cdp_port <= 65535):
            raise ValueError("cdp_port must be an unprivileged port (1024-65535)")

    @property
    def cdp_url(self) -> str:
        return f"http://{self.cdp_host}:{self.cdp_port}"


class ObscuraRunner:
    """Manages an optional obscura CDP process using strict argv-list spawning (no shell=True)."""

    def __init__(self, config: ObscuraRunnerConfig | None = None) -> None:
        self.config = config or ObscuraRunnerConfig()
        self._proc: subprocess.Popen[bytes] | None = None

    def resolve_binary(self) -> Path | None:
        candidate = Path(self.config.binary_path)
        if candidate.is_file():
            return candidate
        found = shutil.which(self.config.binary_path)
        return Path(found) if found else None

    def build_command(self, binary: Path) -> list[str]:
        return [
            str(binary),
            "--host",
            self.config.cdp_host,
            "--port",
            str(self.config.cdp_port),
        ]

    def status(self) -> dict[str, Any]:
        binary = self.resolve_binary()
        running = self._proc is not None and self._proc.poll() is None
        return {
            "engine": "obscura",
            "installed": binary is not None,
            "binary": str(binary) if binary else None,
            "cdp_url": self.config.cdp_url,
            "running": running,
            "chromium_fallback": "opt-in only (install optional extra 'browser')",
        }

    def start(self) -> dict[str, Any]:
        if self._proc is not None and self._proc.poll() is None:
            return {"started": True, "already_running": True, "cdp_url": self.config.cdp_url}
        binary = self.resolve_binary()
        if binary is None:
            return {
                "started": False,
                "reason": "obscura_binary_missing",
                "hint": "Download checksum-verified obscura release binary or enable docker profile 'obscura'.",
            }
        cmd = self.build_command(binary)
        self._proc = subprocess.Popen(  # noqa: S603
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
        return {"started": True, "pid": self._proc.pid, "cdp_url": self.config.cdp_url}

    def stop(self) -> dict[str, Any]:
        if self._proc is None:
            return {"stopped": True, "was_running": False}
        proc = self._proc
        self._proc = None
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        return {"stopped": True, "was_running": True}
