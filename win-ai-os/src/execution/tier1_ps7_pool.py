"""Tier 1 PowerShell 7 runspace pool with fresh scope reset and argv-only safety."""

from __future__ import annotations

import importlib
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from common.schemas import SideEffectClass, ToolContract
from execution.mcp_mesh import SecurityDeniedError, TierUnavailableError, ToolDefinition

_CMDLET_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{1,63}$")
_FORBIDDEN_ARG_RE = re.compile(
    r"(?i)(?:-(?:enc|encodedcommand)\b|\binvoke-expression\b|\biex\b)"
)

DEFAULT_ALLOWED_CMDLETS: frozenset[str] = frozenset(
    {
        "Get-Date",
        "Get-Location",
        "Get-ChildItem",
        "Get-Item",
        "Get-Content",
        "Get-Process",
        "Get-Service",
        "Get-CimInstance",
        "Test-Path",
        "Select-Object",
        "Measure-Object",
        "ConvertTo-Json",
        "Write-Output",
    }
)


class PS7CommandResult(BaseModel):
    """Immutable result emitted by a Tier 1 PowerShell 7 execution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    stdout: str
    stderr: str
    cwd: str
    runspace_id: str
    scope_reset: bool
    duration_ms: float


class SystemTelemetry(BaseModel):
    """Host CPU/memory/OS snapshot exposed via Win32/CIM/psutil telemetry adapter."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cpu_percent: float
    memory_total_mb: int
    memory_used_mb: int
    memory_available_mb: int
    os_name: str
    hostname: str
    source: str


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def validate_ps7_command(
    cmdlet: str,
    args: Sequence[str],
    allowed_cmdlets: frozenset[str],
) -> tuple[str, tuple[str, ...]]:
    """Validate cmdlet allowlist and reject unsafe encoded/eval arguments."""
    if not _CMDLET_NAME_RE.match(cmdlet):
        raise SecurityDeniedError(f"invalid cmdlet syntax: {cmdlet!r}")
    if cmdlet not in allowed_cmdlets:
        raise SecurityDeniedError(f"cmdlet not allowlisted: {cmdlet}")
    cleaned_args: list[str] = []
    for raw in args:
        text = str(raw)
        if "\x00" in text or _FORBIDDEN_ARG_RE.search(text):
            raise SecurityDeniedError(f"disallowed PS7 argument token in {cmdlet}")
        cleaned_args.append(text)
    return cmdlet, tuple(cleaned_args)


def _build_ps7_script(cmdlet: str, args: Sequence[str], cwd: Path, reset_scope: bool) -> str:
    parts: list[str] = ["$ErrorActionPreference = 'Stop'"]
    if reset_scope:
        parts.append("Get-Variable -Scope Local | Remove-Variable -Force -ErrorAction Ignore")
    parts.append(f"Set-Location -LiteralPath {_ps_quote(str(cwd))}")
    quoted_args = " ".join(_ps_quote(arg) for arg in args)
    parts.append(f"{cmdlet} {quoted_args}".strip())
    return "; ".join(parts)


class PS7Backend(ABC):
    """Abstract Tier 1 PowerShell 7 backend."""

    @abstractmethod
    def run(
        self,
        cmdlet: str,
        args: Sequence[str],
        *,
        cwd: Path,
        reset_scope: bool,
        timeout_seconds: int,
    ) -> PS7CommandResult:
        """Execute an allowlisted cmdlet inside a fresh-scope runspace."""

    @abstractmethod
    def get_system_telemetry(self) -> SystemTelemetry:
        """Collect host OS/CPU/RAM telemetry."""


class MockPS7Backend(PS7Backend):
    """Deterministic mock PS7 backend verifying scope resets between DAG calls."""

    def __init__(
        self,
        *,
        default_cwd: Path | str | None = None,
        handlers: Mapping[str, Callable[[Sequence[str], dict[str, str], Path], str]] | None = None,
    ) -> None:
        self._default_cwd = Path(default_cwd) if default_cwd is not None else Path.cwd()
        self._runspace_id = f"mock-rs-{uuid.uuid4().hex[:8]}"
        self._session_vars: dict[str, str] = {}
        self._current_cwd: Path = self._default_cwd
        self._handlers = dict(handlers or {})
        self.call_log: list[tuple[str, tuple[str, ...], bool, str]] = []
        self.reset_count = 0

    def seed_variable(self, name: str, value: str) -> None:
        """Seed a simulated runspace variable to prove scope reset clears bleed."""
        self._session_vars[name] = value

    def set_cwd(self, cwd: Path | str) -> None:
        """Mutate simulated runspace cwd to prove scope reset restores baseline cwd."""
        self._current_cwd = Path(cwd)

    @property
    def session_vars(self) -> dict[str, str]:
        """Expose current simulated runspace variables for assertions."""
        return dict(self._session_vars)

    @property
    def current_cwd(self) -> Path:
        """Expose current simulated runspace working directory."""
        return self._current_cwd

    def run(
        self,
        cmdlet: str,
        args: Sequence[str],
        *,
        cwd: Path,
        reset_scope: bool,
        timeout_seconds: int,
    ) -> PS7CommandResult:
        del timeout_seconds
        start = time.perf_counter()
        if reset_scope:
            self._session_vars.clear()
            self._current_cwd = cwd
            self.reset_count += 1
        handler = self._handlers.get(cmdlet)
        if handler is not None:
            stdout = handler(args, self._session_vars, self._current_cwd)
        elif cmdlet == "Get-Location":
            stdout = str(self._current_cwd)
        elif cmdlet == "Write-Output":
            stdout = " ".join(args)
        else:
            stdout = json.dumps(
                {"cmdlet": cmdlet, "args": list(args), "vars": dict(self._session_vars)}
            )
        self.call_log.append((cmdlet, tuple(args), reset_scope, str(self._current_cwd)))
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return PS7CommandResult(
            exit_code=0,
            stdout=stdout,
            stderr="",
            cwd=str(self._current_cwd),
            runspace_id=self._runspace_id,
            scope_reset=reset_scope,
            duration_ms=elapsed_ms,
        )

    def get_system_telemetry(self) -> SystemTelemetry:
        return SystemTelemetry(
            cpu_percent=12.5,
            memory_total_mb=16384,
            memory_used_mb=6144,
            memory_available_mb=10240,
            os_name="Windows 11 Mock",
            hostname="WINAI-MOCK",
            source="mock_cim",
        )


def _telemetry_from_psutil() -> SystemTelemetry | None:
    try:
        psutil = importlib.import_module("psutil")
    except ImportError:
        return None
    vm = psutil.virtual_memory()
    return SystemTelemetry(
        cpu_percent=float(psutil.cpu_percent(interval=None)),
        memory_total_mb=int(vm.total // (1024 * 1024)),
        memory_used_mb=int(vm.used // (1024 * 1024)),
        memory_available_mb=int(vm.available // (1024 * 1024)),
        os_name=platform.platform(),
        hostname=platform.node(),
        source="psutil",
    )


class SubprocessPS7Backend(PS7Backend):
    """Argv-only pwsh subprocess runner (no shell wrapper, fresh process per call)."""

    def __init__(self, pwsh_executable: str | None = None) -> None:
        self._pwsh = pwsh_executable

    def _resolve_pwsh(self) -> str:
        resolved = self._pwsh or shutil.which("pwsh")
        if not resolved or not Path(resolved).exists():
            raise TierUnavailableError("pwsh executable not found")
        return resolved

    def run(
        self,
        cmdlet: str,
        args: Sequence[str],
        *,
        cwd: Path,
        reset_scope: bool,
        timeout_seconds: int,
    ) -> PS7CommandResult:
        pwsh = self._resolve_pwsh()
        script = _build_ps7_script(cmdlet, args, cwd, reset_scope)
        argv = [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script]
        start = time.perf_counter()
        completed = subprocess.run(  # noqa: S603 - validated argv-only pwsh, shell=False
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
            check=False,
        )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return PS7CommandResult(
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            cwd=str(cwd),
            runspace_id=f"proc-{uuid.uuid4().hex[:8]}",
            scope_reset=reset_scope,
            duration_ms=elapsed_ms,
        )

    def get_system_telemetry(self) -> SystemTelemetry:
        snap = _telemetry_from_psutil()
        if snap is not None:
            return snap
        return SystemTelemetry(
            cpu_percent=0.0,
            memory_total_mb=0,
            memory_used_mb=0,
            memory_available_mb=0,
            os_name=platform.platform(),
            hostname=platform.node() or os.environ.get("COMPUTERNAME", "unknown"),
            source="stdlib_fallback",
        )


class PS7Pool:
    """Bounded Tier 1 PowerShell 7 pool enforcing cmdlet allowlist and fresh scope resets."""

    def __init__(
        self,
        backend: PS7Backend,
        *,
        max_runspaces: int = 2,
        default_cwd: Path | str | None = None,
        allowed_cmdlets: frozenset[str] = DEFAULT_ALLOWED_CMDLETS,
        reset_scope_per_call: bool = True,
    ) -> None:
        if max_runspaces < 1:
            raise ValueError("max_runspaces must be >= 1")
        self._backend = backend
        self._semaphore = threading.BoundedSemaphore(max_runspaces)
        self._default_cwd = Path(default_cwd) if default_cwd is not None else Path.cwd()
        self._allowed = allowed_cmdlets
        self._reset_scope_per_call = reset_scope_per_call

    def execute(
        self,
        cmdlet: str,
        args: Sequence[str] = (),
        *,
        cwd: Path | str | None = None,
        timeout_seconds: int = 30,
    ) -> PS7CommandResult:
        """Validate allowlist, acquire runspace slot, and execute with fresh scope reset."""
        clean_cmdlet, clean_args = validate_ps7_command(cmdlet, args, self._allowed)
        target_cwd = Path(cwd) if cwd is not None else self._default_cwd
        with self._semaphore:
            return self._backend.run(
                clean_cmdlet,
                clean_args,
                cwd=target_cwd,
                reset_scope=self._reset_scope_per_call,
                timeout_seconds=timeout_seconds,
            )

    def get_telemetry(self) -> SystemTelemetry:
        """Return host system telemetry via backend adapter."""
        return self._backend.get_system_telemetry()

    def as_tool_definitions(self) -> tuple[ToolDefinition, ...]:
        """Expose Tier 1 tools ready to register in ExecutionMesh."""
        ps_contract = ToolContract(
            name="tier1.ps7_run",
            side_effect_class=SideEffectClass.READ,
            pre_condition="cmdlet is allowlisted and shell-free",
            post_condition="exit_code == 0 with fresh runspace scope reset",
            rollback_hint="read-only fresh-scope invocation requires no rollback",
            description="Execute an allowlisted PowerShell 7 cmdlet with scope reset",
        )
        tel_contract = ToolContract(
            name="tier1.system_telemetry",
            side_effect_class=SideEffectClass.READ,
            pre_condition="local host telemetry interface available",
            post_condition="returns structured OS/CPU/RAM telemetry snapshot",
            rollback_hint="read-only telemetry query",
            description="Query host OS/CPU/RAM telemetry",
        )

        def _exec_ps(args: Mapping[str, Any]) -> dict[str, Any]:
            cmdlet = str(args.get("cmdlet", ""))
            raw_args = args.get("args", [])
            arg_list = [str(item) for item in raw_args] if isinstance(raw_args, Sequence) else []
            res = self.execute(cmdlet, arg_list)
            return res.model_dump(mode="json")

        def _exec_tel(_: Mapping[str, Any]) -> dict[str, Any]:
            return self.get_telemetry().model_dump(mode="json")

        return (
            ToolDefinition(contract=ps_contract, execute=_exec_ps, tier=1),
            ToolDefinition(contract=tel_contract, execute=_exec_tel, tier=1),
        )
