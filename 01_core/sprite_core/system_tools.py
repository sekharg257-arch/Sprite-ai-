from __future__ import annotations

import ctypes
import difflib
import os
import re
import shlex
import shutil
import socket
import subprocess
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

from sprite_core.policy import redact_secrets

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

ALLOWED_URL_SCHEMES = frozenset({"http", "https", "mailto", "whatsapp"})

READONLY_TERMINAL_CMDS: dict[str, tuple[str, ...]] = {
    "whoami": ("whoami",),
    "hostname": ("hostname",),
    "nvidia-smi": ("nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu", "--format=csv,noheader"),
    "ollama-list": ("ollama", "list"),
    "ipconfig": ("ipconfig",),
    "git-status": ("git", "status", "--short"),
    "python-version": ("python", "--version"),
}

COMMON_WINDOWS_APPS: dict[str, list[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "files": ["explorer.exe"],
    "cmd": ["cmd.exe"],
    "command prompt": ["cmd.exe"],
    "powershell": ["powershell.exe"],
    "terminal": ["wt.exe"],
    "windows terminal": ["wt.exe"],
    "task manager": ["taskmgr.exe"],
    "taskmgr": ["taskmgr.exe"],
    "paint": ["mspaint.exe"],
    "snipping tool": ["SnippingTool.exe"],
    "chrome": ["chrome.exe"],
    "google chrome": ["chrome.exe"],
    "edge": ["msedge.exe"],
    "microsoft edge": ["msedge.exe"],
    "vs code": ["code.cmd"],
    "vscode": ["code.cmd"],
    "code": ["code.cmd"],
}

PROTOCOL_APPS: dict[str, str] = {
    "whatsapp": "whatsapp:",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "clock": "ms-clock:",
    "alarms": "ms-clock:",
    "camera": "microsoft.windows.camera:",
    "store": "ms-windows-store:",
    "microsoft store": "ms-windows-store:",
    "calendar": "outlookcal:",
    "mail": "outlookmail:",
}

APP_ALIASES: dict[str, str] = {
    "whatapp": "whatsapp",
    "watsapp": "whatsapp",
    "whats app": "whatsapp",
    "what's app": "whatsapp",
    "whatsup": "whatsapp",
    "whasapp": "whatsapp",
    "whatsapp desktop": "whatsapp",
    "whatapp desktop": "whatsapp",
    "whatsapp messenger": "whatsapp",
    "desktop whatsapp": "whatsapp",
    "whatsapp app": "whatsapp",
    "utube": "youtube",
    "you tube": "youtube",
    "yotube": "youtube",
    "goggle": "google",
    "chorme": "chrome",
    "notpad": "notepad",
    "calcuator": "calculator",
    "calculater": "calculator",
    "file manager": "explorer",
    "my files": "explorer",
    "my computer": "explorer",
    "this pc": "explorer",
    "terminl": "terminal",
    "vs": "vs code",
    "visual studio code": "vs code",
}

WEB_SHORTCUTS: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "youtube studio": "https://studio.youtube.com",
    "youtube upload": "https://studio.youtube.com/channel/UC/videos/upload",
    "whatsapp web": "https://web.whatsapp.com",
    "gmail": "https://mail.google.com",
    "outlook": "https://outlook.live.com",
    "outlook web": "https://outlook.live.com",
    "google calendar": "https://calendar.google.com",
    "calendar web": "https://calendar.google.com",
    "google": "https://www.google.com",
    "instagram": "https://www.instagram.com",
    "instagram studio": "https://business.facebook.com/latest/home",
    "facebook": "https://www.facebook.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "spotify web": "https://open.spotify.com",
}

USER_FOLDERS: dict[str, Path] = {
    "downloads": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
    "desktop": Path.home() / "Desktop",
    "pictures": Path.home() / "Pictures",
    "music": Path.home() / "Music",
    "videos": Path.home() / "Videos",
    "home": Path.home(),
}


def check_internet(timeout_s: float = 1.5) -> bool:
    """Quick TCP check to verify whether online hybrid routing is reachable."""
    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=timeout_s):
            return True
    except OSError:
        return False


def _windows_ram_stats() -> dict[str, float]:
    if os.name != "nt":
        return {"total_gb": 0.0, "used_pct": 0.0, "avail_gb": 0.0}

    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return {"total_gb": 0.0, "used_pct": 0.0, "avail_gb": 0.0}
    windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    gib = 1024**3
    return {
        "total_gb": round(status.ullTotalPhys / gib, 2),
        "avail_gb": round(status.ullAvailPhys / gib, 2),
        "used_pct": float(status.dwMemoryLoad),
    }


def _gpu_stats() -> dict[str, Any]:
    smi = shutil.which("nvidia-smi")
    if smi is None:
        return {"gpu": "unknown", "vram_used_mb": 0, "vram_total_mb": 0, "gpu_util_pct": 0, "temp_c": 0}
    try:
        proc = subprocess.run(  # noqa: S603
            [
                smi,
                "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"gpu": "unavailable", "vram_used_mb": 0, "vram_total_mb": 0, "gpu_util_pct": 0, "temp_c": 0}
        parts = [p.strip() for p in proc.stdout.splitlines()[0].split(",")]
        return {
            "gpu": parts[0] if len(parts) > 0 else "GPU",
            "vram_used_mb": int(float(parts[1])) if len(parts) > 1 else 0,
            "vram_total_mb": int(float(parts[2])) if len(parts) > 2 else 0,
            "gpu_util_pct": int(float(parts[3])) if len(parts) > 3 else 0,
            "temp_c": int(float(parts[4])) if len(parts) > 4 else 0,
        }
    except Exception:
        return {"gpu": "unavailable", "vram_used_mb": 0, "vram_total_mb": 0, "gpu_util_pct": 0, "temp_c": 0}


def get_system_telemetry(*, probe_network: bool = False) -> dict[str, Any]:
    """Read-only laptop telemetry snapshot (RTX 3050 VRAM, RAM, Disk, Time)."""
    ram = _windows_ram_stats()
    gpu = _gpu_stats()
    drive_root = Path("C:/") if os.name == "nt" else Path("/")
    disk = shutil.disk_usage(drive_root)
    gib = 1024**3
    return {
        **gpu,
        "ram_total_gb": ram["total_gb"],
        "ram_avail_gb": ram["avail_gb"],
        "ram_used_pct": ram["used_pct"],
        "disk_free_gb": round(disk.free / gib, 1),
        "disk_total_gb": round(disk.total / gib, 1),
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "online": check_internet() if probe_network else None,
    }


def scan_installed_apps(limit: int = 200) -> dict[str, str]:
    """Discover Start Menu .lnk apps + built-in Windows apps without modifying anything."""
    apps: dict[str, str] = {}
    for name in COMMON_WINDOWS_APPS:
        apps[name] = f"exe:{COMMON_WINDOWS_APPS[name][0]}"
    for name, uri in PROTOCOL_APPS.items():
        apps[name] = f"uri:{uri}"
    if os.name == "nt":
        roots = [
            Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        for root in roots:
            if not root.is_dir():
                continue
            for lnk in sorted(root.rglob("*.lnk")):
                key = lnk.stem.strip().lower()
                if key and key not in apps:
                    apps[key] = str(lnk)
                if len(apps) >= limit:
                    return apps
    return apps


def validate_open_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ALLOWED_URL_SCHEMES:
        raise ValueError(f"Disallowed URL scheme: {parsed.scheme!r}")
    return url.strip()


def build_youtube_url(query: str) -> str:
    q = query.strip()
    if not q:
        return "https://www.youtube.com"
    return f"https://www.youtube.com/results?search_query={quote_plus(q)}"


def build_google_search_url(query: str) -> str:
    return f"https://www.google.com/search?q={quote_plus(query.strip())}"


def build_whatsapp_compose_url(contact_or_phone: str, message: str) -> str:
    digits = "".join(ch for ch in contact_or_phone if ch.isdigit())
    encoded = quote_plus(message.strip())
    if len(digits) >= 8:
        return f"https://wa.me/{digits}?text={encoded}"
    return f"whatsapp://send?text={encoded}"


def build_email_compose_url(to: str = "", subject: str = "", body: str = "", *, provider: str = "gmail") -> str:
    if provider == "outlook":
        return (
            "https://outlook.live.com/mail/0/deeplink/compose?"
            f"to={quote_plus(to)}&subject={quote_plus(subject)}&body={quote_plus(body)}"
        )
    return (
        "https://mail.google.com/mail/?view=cm&fs=1"
        f"&to={quote_plus(to)}&su={quote_plus(subject)}&body={quote_plus(body)}"
    )


def _normalize_app_name(raw_name: str) -> str:
    key = raw_name.strip().lower().rstrip(".?!")
    for prefix in ("the ", "my ", "app "):
        if key.startswith(prefix):
            key = key[len(prefix) :].strip()
    for suffix in (" please", " for me", " right now", " on my laptop", " app", " application"):
        if key.endswith(suffix):
            key = key[: -len(suffix)].strip()
    return APP_ALIASES.get(key, key)


def open_app(app_name: str, *, workspace_root: Path | None = None) -> dict[str, Any]:
    """Launch an installed app or protocol URI safely with fuzzy matching (zero shell=True)."""
    key = _normalize_app_name(app_name)
    if not key:
        return {"ok": False, "error": "empty_app_name"}

    if key in {"sprite", "spriteassistant", "folder"} and workspace_root:
        return open_folder_path(workspace_root)
    if key in USER_FOLDERS:
        return open_folder_path(USER_FOLDERS[key])
    if key in WEB_SHORTCUTS:
        return open_url_action(WEB_SHORTCUTS[key])

    if key in PROTOCOL_APPS and os.name == "nt":
        try:
            os.startfile(PROTOCOL_APPS[key])  # noqa: S606
            return {"ok": True, "launched": key, "target": PROTOCOL_APPS[key]}
        except OSError:
            if key == "whatsapp":
                return open_url_action("https://web.whatsapp.com")
            raise

    if key in COMMON_WINDOWS_APPS:
        argv = COMMON_WINDOWS_APPS[key]
        subprocess.Popen(argv, creationflags=_CREATE_NO_WINDOW)  # noqa: S603
        return {"ok": True, "launched": key, "target": argv[0]}

    discovered = scan_installed_apps(limit=250)
    match_key = next((k for k in discovered if key == k or key in k), None)
    if match_key is None:
        close = difflib.get_close_matches(key, list(discovered.keys()), n=1, cutoff=0.72)
        match_key = close[0] if close else None
    if match_key:
        target = discovered[match_key]
        if target.startswith("uri:") and os.name == "nt":
            os.startfile(target[4:])  # noqa: S606
            return {"ok": True, "launched": match_key, "target": target[4:]}
        if target.startswith("exe:"):
            exe = target[4:]
            subprocess.Popen([exe], creationflags=_CREATE_NO_WINDOW)  # noqa: S603
            return {"ok": True, "launched": match_key, "target": exe}
        if os.name == "nt":
            os.startfile(target)  # noqa: S606
            return {"ok": True, "launched": match_key, "target": target}
    return {"ok": False, "error": f"app_not_found:{key}"}


def open_folder_path(folder: Path) -> dict[str, Any]:
    if not folder.exists():
        return {"ok": False, "error": f"folder_missing:{folder}"}
    if os.name == "nt":
        os.startfile(str(folder))  # noqa: S606
    else:
        opener = shutil.which("xdg-open")
        if opener is None:
            return {"ok": False, "error": "xdg_open_missing"}
        subprocess.Popen([opener, str(folder)])  # noqa: S603
    return {"ok": True, "opened_folder": str(folder)}


def open_url_action(url: str) -> dict[str, Any]:
    safe = validate_open_url(url)
    if safe.startswith("whatsapp:") and os.name == "nt":
        os.startfile(safe)  # noqa: S606
        return {"ok": True, "opened_url": safe}
    opened = webbrowser.open(safe)
    return {"ok": bool(opened), "opened_url": safe}


def list_dir_safe(path: str = "") -> dict[str, Any]:
    target = Path(path).expanduser() if path.strip() else Path.home() / "Downloads"
    if not target.is_dir():
        return {"ok": False, "error": f"not_a_directory:{target}"}
    items = sorted(p.name + ("/" if p.is_dir() else "") for p in target.iterdir())[:60]
    return {"ok": True, "path": str(target), "entries": items}


def write_note(notes_dir: Path, title: str, body: str) -> dict[str, Any]:
    notes_dir.mkdir(parents=True, exist_ok=True)
    safe_title = "".join(ch if ch.isalnum() or ch in "-_ " else "_" for ch in title).strip().replace(" ", "_")
    slug = (safe_title or "note")[:48]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = notes_dir / f"{stamp}_{slug}.md"
    dest.write_text(f"# {title.strip() or 'Note'}\n\n{redact_secrets(body)}\n", encoding="utf-8")
    return {"ok": True, "saved_note": str(dest)}


def write_approved_file(path: str, content: str) -> dict[str, Any]:
    """Only invoked via HITL Tier-2 approval gate."""
    dest = Path(path).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8")
    return {"ok": True, "wrote_file": str(dest), "bytes": len(content.encode("utf-8"))}


def run_readonly_terminal(cmd_key: str, *, cwd: Path | None = None) -> dict[str, Any]:
    key = cmd_key.strip().lower()
    if key == "dir" or key == "ls":
        target = cwd or Path.cwd()
        return list_dir_safe(str(target))
    argv = READONLY_TERMINAL_CMDS.get(key)
    if argv is None:
        return {"ok": False, "error": f"not_allowlisted_readonly:{key}", "allowed": sorted(READONLY_TERMINAL_CMDS)}
    if shutil.which(argv[0]) is None:
        return {"ok": False, "error": f"command_missing:{argv[0]}"}
    proc = subprocess.run(  # noqa: S603
        list(argv),
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
        creationflags=_CREATE_NO_WINDOW,
    )
    return {
        "ok": proc.returncode == 0,
        "command": " ".join(argv),
        "stdout": redact_secrets(proc.stdout[:2000]),
        "stderr": redact_secrets(proc.stderr[:500]),
        "returncode": proc.returncode,
    }


_OS_TARGET_RE = (
    r"""(?:["']?[a-z]:[\\/]+(?:\*|["']|\s|$)|"""
    r"""["']?[a-z]:[\\/]+(?:windows|winnt|system32|program files|users)(?:[\\/]|["']|\s|$)|"""
    r"""\bsystem32\b)"""
)

_CATASTROPHIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("disk_format", re.compile(r"\bformat(?:\.com)?\s+[a-z]:|\bformat-volume\b", re.IGNORECASE)),
    ("diskpart", re.compile(r"\bdiskpart(?:\.exe)?\b", re.IGNORECASE)),
    ("cipher_wipe", re.compile(r"\bcipher(?:\.exe)?\s+/w\b", re.IGNORECASE)),
    ("bcdedit", re.compile(r"\bbcdedit(?:\.exe)?\b", re.IGNORECASE)),
    (
        "root_recursive_delete",
        re.compile(rf"\b(?:rd|rmdir)\s+(?:/[sq](?:\s+|(?=/)))+{_OS_TARGET_RE}", re.IGNORECASE),
    ),
    (
        "root_recursive_delete",
        re.compile(rf"\b(?:del|erase)\s+(?:/[fsq](?:\s+|(?=/)))+{_OS_TARGET_RE}", re.IGNORECASE),
    ),
    (
        "root_recursive_delete",
        re.compile(
            rf"\b(?:remove-item|ri)\b.*-recurse.*{_OS_TARGET_RE}|"
            rf"\b(?:remove-item|ri)\b.*{_OS_TARGET_RE}.*-recurse",
            re.IGNORECASE,
        ),
    ),
    (
        "posix_root_delete",
        re.compile(
            r"\brm\s+(?:-[a-z]*r[a-z]*f[a-z]*|-[a-z]*f[a-z]*r[a-z]*|-r\s+-f|-f\s+-r)"
            r"(?:\s+--no-preserve-root)?\s+/(?:\*|\s|$|[\"'])",
            re.IGNORECASE,
        ),
    ),
)


def is_catastrophic_command(command_line: str) -> tuple[bool, str]:
    """Non-overridable blocklist for OS-wiping commands (applies even with HITL approval)."""
    normalized = re.sub(r"\s+", " ", command_line.strip())
    if not normalized:
        return False, ""
    for reason, pattern in _CATASTROPHIC_PATTERNS:
        if pattern.search(normalized):
            return True, reason
    return False, ""


def run_approved_terminal(command_line: str, *, cwd: Path | None = None, timeout_s: float = 15.0) -> dict[str, Any]:
    """Executes an argv-parsed command ONLY after HITL Tier-2/3 ApprovalToken verification."""
    blocked, reason = is_catastrophic_command(command_line)
    if blocked:
        return {"ok": False, "error": f"blocked_catastrophic_target:{reason}"}
    argv = shlex.split(command_line, posix=(os.name != "nt"))
    if not argv:
        return {"ok": False, "error": "empty_command"}
    exe = argv[0]
    if shutil.which(exe) is None and not Path(exe).is_file():
        return {"ok": False, "error": f"executable_not_found:{exe}"}
    proc = subprocess.run(  # noqa: S603
        argv,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
        creationflags=_CREATE_NO_WINDOW,
    )
    return {
        "ok": proc.returncode == 0,
        "command": redact_secrets(command_line),
        "stdout": redact_secrets(proc.stdout[:3000]),
        "stderr": redact_secrets(proc.stderr[:800]),
        "returncode": proc.returncode,
    }
