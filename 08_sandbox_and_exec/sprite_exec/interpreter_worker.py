from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from sprite_core.policy import redact_secrets

VALID_SANDBOX_MODES = frozenset({"read-only", "workspace-write"})
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


@dataclass(frozen=True)
class ExecResult:
    ok: bool
    sandbox_mode: str
    stdout: str
    stderr: str
    returncode: int
    engine: str = "open-interpreter-rs-wsl"
    parsed_events: tuple[dict[str, Any], ...] = ()


class ExecPort(ABC):
    """Unified sandboxed execution port preventing raw host shell calls."""

    @abstractmethod
    async def run_task(
        self,
        prompt: str,
        *,
        sandbox_mode: str = "read-only",
        timeout_seconds: float = 30.0,
    ) -> ExecResult: ...

    @abstractmethod
    def health(self) -> dict[str, Any]: ...


class OpenInterpreterWorker(ExecPort):
    """Invokes Apache-2.0 Rust OpenInterpreter (`interpreter exec --json`) inside WSL2."""

    def __init__(
        self,
        *,
        wsl_binary: str = "wsl",
        distro: str = "Ubuntu",
        interpreter_binary: str = "interpreter",
        default_sandbox: str = "read-only",
    ) -> None:
        if default_sandbox not in VALID_SANDBOX_MODES:
            raise ValueError(f"Unsupported sandbox mode: {default_sandbox!r}")
        self.wsl_binary = wsl_binary
        self.distro = distro
        self.interpreter_binary = interpreter_binary
        self.default_sandbox = default_sandbox

    def build_argv(self, prompt: str, *, sandbox_mode: str | None = None) -> list[str]:
        mode = sandbox_mode or self.default_sandbox
        if mode not in VALID_SANDBOX_MODES:
            raise ValueError(f"Disallowed sandbox mode: {mode!r}; allowed={sorted(VALID_SANDBOX_MODES)}")
        return [
            self.wsl_binary,
            "-d",
            self.distro,
            "--",
            self.interpreter_binary,
            "exec",
            "--json",
            "--sandbox",
            mode,
            "--ask-for-approval",
            "on-request",
            prompt,
        ]

    def health(self) -> dict[str, Any]:
        wsl_path = shutil.which(self.wsl_binary)
        return {
            "engine": "open-interpreter-rs",
            "license": "Apache-2.0",
            "wsl_available": wsl_path is not None,
            "distro": self.distro,
            "interpreter_binary": self.interpreter_binary,
            "allowed_modes": sorted(VALID_SANDBOX_MODES),
            "raw_host_shell": False,
        }

    def _run_blocking(self, argv: list[str], timeout_seconds: float) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )

    async def run_task(
        self,
        prompt: str,
        *,
        sandbox_mode: str = "read-only",
        timeout_seconds: float = 30.0,
    ) -> ExecResult:
        if not prompt.strip():
            raise ValueError("Execution prompt must be non-empty")
        argv = self.build_argv(prompt, sandbox_mode=sandbox_mode)
        if shutil.which(self.wsl_binary) is None:
            return ExecResult(
                ok=False,
                sandbox_mode=sandbox_mode,
                stdout="",
                stderr="wsl_unavailable: install WSL2 + Apache-2.0 Rust open-interpreter binary",
                returncode=127,
            )
        try:
            proc = await asyncio.to_thread(self._run_blocking, argv, timeout_seconds)
        except subprocess.TimeoutExpired:
            return ExecResult(
                ok=False,
                sandbox_mode=sandbox_mode,
                stdout="",
                stderr=f"timeout_after_{timeout_seconds}s",
                returncode=124,
            )
        events: list[dict[str, Any]] = []
        for line in proc.stdout.splitlines():
            line_s = line.strip()
            if not line_s.startswith("{"):
                continue
            try:
                parsed = json.loads(line_s)
                if isinstance(parsed, dict):
                    events.append(parsed)
            except json.JSONDecodeError:
                continue
        return ExecResult(
            ok=proc.returncode == 0,
            sandbox_mode=sandbox_mode,
            stdout=redact_secrets(proc.stdout),
            stderr=redact_secrets(proc.stderr),
            returncode=proc.returncode,
            parsed_events=tuple(events),
        )
