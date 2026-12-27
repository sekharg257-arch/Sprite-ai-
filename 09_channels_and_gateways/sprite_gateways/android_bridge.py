from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from typing import Any

from sprite_core.policy import redact_secrets
from sprite_gateways.base import BasePlatformAdapter, PairingAllowlist

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class AndroidBridgeAdapter(BasePlatformAdapter):
    """Opt-in ADB bridge using strict argv-list execution (never shell=True)."""

    channel_name = "android_adb"

    def __init__(
        self,
        allowlist: PairingAllowlist | None = None,
        *,
        adb_binary: str = "adb",
    ) -> None:
        super().__init__(allowlist)
        self.adb_binary = adb_binary

    def _run_devices(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [self.adb_binary, "devices"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )

    async def list_devices(self) -> dict[str, Any]:
        if shutil.which(self.adb_binary) is None:
            return {"ok": False, "error": "adb_not_installed", "devices": []}
        proc = await asyncio.to_thread(self._run_devices)
        devices: list[str] = []
        for line in proc.stdout.splitlines()[1:]:
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                devices.append(parts[0])
        return {"ok": proc.returncode == 0, "devices": devices}

    async def send(self, chat_id: str, text: str) -> dict[str, Any]:
        if not self.allowlist.is_allowed(chat_id):
            return {"ok": False, "error": "device_not_paired"}
        return {
            "ok": True,
            "channel": self.channel_name,
            "device": chat_id,
            "preview": redact_secrets(text)[:160],
            "requires_hitl": True,
        }
