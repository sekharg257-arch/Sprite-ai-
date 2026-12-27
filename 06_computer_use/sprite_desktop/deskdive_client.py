from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sprite_core.policy import redact_secrets
from sprite_desktop.port import (
    UNTRUSTED_SCREEN_TAG,
    DesktopAction,
    DesktopObservation,
    DesktopPort,
)

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


@dataclass(frozen=True)
class DeskDiveConfig:
    """Configuration for the isolated DeskDive Rust stdio MCP server."""

    binary_path: str = "deskdive"
    kill_abort_budget_ms: int = 200
    call_timeout_seconds: float = 10.0


class DeskDiveClient(DesktopPort):
    """Stdio MCP client wrapper for DeskDive with <200ms kill-switch abort hook."""

    def __init__(self, config: DeskDiveConfig | None = None) -> None:
        self.config = config or DeskDiveConfig()
        self._proc: subprocess.Popen[str] | None = None
        self._halted = False
        self._req_id = 0

    def resolve_binary(self) -> Path | None:
        candidate = Path(self.config.binary_path)
        if candidate.is_file():
            return candidate
        found = shutil.which(self.config.binary_path)
        return Path(found) if found else None

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def _build_rpc(self, tool_name: str, arguments: dict[str, Any]) -> str:
        frame = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
        return json.dumps(frame, separators=(",", ":"))

    async def _call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._halted and tool_name != "session_stop":
            return {"ok": False, "error": "session_halted_by_kill_switch"}
        binary = self.resolve_binary()
        if binary is None and self._proc is None:
            return {
                "ok": False,
                "error": "deskdive_binary_missing",
                "hint": "Install checksum-verified DeskDive release binary from lymvista/DeskDive.",
            }
        if self._proc is None and binary is not None:
            self._proc = subprocess.Popen(  # noqa: S603
                [str(binary), "--mcp-stdio"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                creationflags=_CREATE_NO_WINDOW,
            )
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdout is None:
            return {"ok": False, "error": "deskdive_pipe_unavailable"}
        payload = self._build_rpc(tool_name, arguments) + "\n"
        try:
            await asyncio.wait_for(
                asyncio.to_thread(self._send_and_read, proc, payload),
                timeout=self.config.call_timeout_seconds,
            )
        except TimeoutError:
            await self.session_stop("rpc_timeout")
            return {"ok": False, "error": "deskdive_timeout"}
        except Exception as exc:
            return {"ok": False, "error": redact_secrets(str(exc))}
        return {"ok": True, "tool": tool_name}

    @staticmethod
    def _send_and_read(proc: subprocess.Popen[str], payload: str) -> str:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(payload)
        proc.stdin.flush()
        return proc.stdout.readline()

    async def desktop_observe(self) -> DesktopObservation:
        res = await self._call_tool("desktop_observe", {})
        return DesktopObservation(
            window_title=str(res.get("window_title", "")),
            text_summary=redact_secrets(str(res.get("error", ""))),
            source_trust=UNTRUSTED_SCREEN_TAG,
        )

    async def desktop_act(self, action: DesktopAction) -> dict[str, Any]:
        return await self._call_tool(
            "desktop_act",
            {"action_type": action.action_type, "target": action.target, "text": action.text},
        )

    async def overlay_annotate(self, label: str, x: int, y: int) -> dict[str, Any]:
        return await self._call_tool("overlay_annotate", {"label": label, "x": x, "y": y})

    async def session_status(self) -> dict[str, Any]:
        binary = self.resolve_binary()
        return {
            "engine": "deskdive",
            "installed": binary is not None,
            "halted": self._halted,
            "running": self._proc is not None and self._proc.poll() is None,
        }

    async def session_resume(self) -> dict[str, Any]:
        self._halted = False
        return {"ok": True, "halted": False}

    async def session_stop(self, reason: str = "user_kill_switch") -> dict[str, Any]:
        started = time.perf_counter()
        self._halted = True
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                await asyncio.to_thread(proc.wait, 0.15)
            except subprocess.TimeoutExpired:
                proc.kill()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return {
            "ok": True,
            "stopped": True,
            "reason": reason,
            "abort_ms": round(elapsed_ms, 2),
            "within_budget": elapsed_ms <= self.config.kill_abort_budget_ms,
        }
