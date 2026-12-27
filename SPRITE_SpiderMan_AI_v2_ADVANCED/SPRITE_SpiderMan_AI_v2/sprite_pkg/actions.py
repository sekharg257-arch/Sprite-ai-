"""System actions: apps, volume, brightness, wifi, screenshot, clipboard, files, stats, routines.
Design rules: shell=False wherever possible, lazy optional imports, every failure returns a human sentence."""
from __future__ import annotations
import os, platform, subprocess, webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus
from .nlu import fuzzy_app
from .logger import get_logger
log = get_logger("actions")

BASE = Path(__file__).resolve().parent.parent
IS_WIN, IS_MAC = platform.system() == "Windows", platform.system() == "Darwin"
HOME = Path.home()

def open_url(url): webbrowser.open(url); return url

def open_target(target: str, cfg) -> str:
    t = target.lower().strip()
    app_key = fuzzy_app(t, cfg.apps)
    if app_key: cmd = cfg.apps[app_key]; label = app_key
    else: cmd, label = target, target
    if str(cmd).startswith(("http://", "https://")):
        webbrowser.open(str(cmd)); return f"Opening {label} for you, boss."
    try:
        if IS_WIN:
            if str(cmd).endswith(":") or "://" in str(cmd): os.startfile(str(cmd))  # type: ignore[attr-defined]
            else: subprocess.Popen(str(cmd), shell=True)
        elif IS_MAC: subprocess.Popen(["open", "-a", str(cmd) if not str(cmd).startswith("http") else str(cmd)])
        else: subprocess.Popen(f"{cmd} >/dev/null 2>&1 &", shell=True)
        return f"Opening {label} for you, boss."
    except Exception as e:
        log.warning("open %s failed: %s", target, e)
        return f"I couldn't open {label}, boss. Tip: check its name/path in config.json apps."

def close_app(name: str) -> str:
    if IS_WIN:
        exe = {"chrome": "chrome.exe", "notepad": "notepad.exe", "calculator": "CalculatorApp.exe",
               "paint": "mspaint.exe", "spotify": "Spotify.exe", "vs code": "Code.exe", "code": "Code.exe"}.get(name.lower(), name)
        subprocess.run(["taskkill", "/IM", exe, "/F"], capture_output=True)
    else:
        subprocess.run(["pkill", "-f", name], capture_output=True)
    return f"Closed {name}, boss."

def screenshot() -> str:
    path = BASE / f"screenshot_{datetime.now():%Y%m%d_%H%M%S}.png"
    try:
        from PIL import ImageGrab; ImageGrab.grab().save(path)
    except Exception:
        try:
            import pyautogui; pyautogui.screenshot(str(path))
        except Exception:
            return "Screenshot needs Pillow, boss — re-run INSTALL.bat once, then try again."
    return f"Screenshot saved as {path.name} in the SPRITE folder, boss."

def _win_audio():
    from pycaw.pycaw import AudioUtilities, Constant
    from ctypes import cast, POINTER
    from comtypes import CLSCTX_ALL
    vol_cls = Constant.IAudioEndpointVolume
    speakers = AudioUtilities.GetSpeakers()
    interface = speakers.Activate(vol_cls, CLSCTX_ALL, None)
    return cast(interface, POINTER(vol_cls))

def set_volume(level: int | None = None, absolute: int | None = None) -> str:
    """level = delta percent (+15/-15), 0 = mute toggle, absolute = 0..100"""
    try:
        if IS_WIN:
            vol = _win_audio(); cur = vol.GetMasterVolumeLevelScalar()
            if absolute is not None: new = max(0.0, min(1.0, absolute / 100))
            elif level == 0: new = 0.0 if cur > 0 else 0.5
            else: new = max(0.0, min(1.0, cur + (level or 0) / 100))
            vol.SetMasterVolumeLevelScalar(new, None)
            return f"Volume is now {int(new*100)} percent, boss."
        if IS_MAC:
            script = f"set volume output volume {absolute}" if absolute is not None else "set volume output muted true" if level == 0 else f"set volume output volume (output volume of (get volume) {'+' if (level or 0)>0 else ''}{level})"
            subprocess.run(["osascript", "-e", script], capture_output=True)
            return "Volume adjusted, boss."
        if level: subprocess.run(f"amixer -D pulse sset Master {level:+d}% >/dev/null 2>&1", shell=True)
        return "Volume adjusted, boss."
    except Exception:
        return "Volume control needs the Windows audio library, boss — run INSTALL.bat, then try again."

def set_brightness(pct: int) -> str:
    pct = max(1, min(100, pct))
    if IS_WIN:
        try:
            ps = (f"$b=(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods);"
                  f"$b.WmiSetBrightness(1,{pct})")
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=15)
            return f"Brightness set to {pct} percent, boss."
        except Exception: pass
    if IS_MAC: return "Brightness control on Mac needs a helper app, boss — use your keyboard brightness keys."
    return f"On {platform.system()}, adjust brightness from your quick-settings panel, boss. (I tried for {pct}%.)"

def wifi_info() -> str:
    try:
        if IS_WIN:
            out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                if "SSID" in line and "BSSID" not in line: return f"You're connected to Wi-Fi: {line.split(':')[-1].strip()}, boss."
            return "Wi-Fi looks off or disconnected, boss."
        if IS_MAC:
            out = subprocess.run(["networksetup", "-getairportnetwork", "en0"], capture_output=True, text=True).stdout
            return out.strip() + ", boss."
        out = subprocess.run(["nmcli", "-t", "-f", "active,ssid", "dev", "wifi"], capture_output=True, text=True, timeout=10).stdout
        return ("Connected to: " + out.strip().split(":")[-1] + ", boss.") if out.strip() else "Wi-Fi info unavailable, boss."
    except Exception:
        return "I couldn't read Wi-Fi status on this system right now, boss."

def battery_info() -> str:
    try:
        import psutil; b = psutil.battery()
        if b:
            plug = "plugged in" if b.power_plugged else "on battery"
            hrs = "" if b.power_plugged or b.secsleft in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) else f" About {round(b.secsleft/3600,1)} hours left."
            return f"Battery is at {b.percent} percent, {plug}.{hrs}"
    except Exception: pass
    return "I can't read the battery on this system right now, boss."

def system_stats() -> str:
    s = f"{platform.system()} {platform.release()} • Python {platform.python_version()} • {os.cpu_count()} CPU cores"
    try:
        import psutil
        s += f" • CPU {psutil.cpu_percent(interval=0.3):.0f}% • RAM {psutil.virtual_memory().percent:.0f}% used"
        top = sorted(psutil.process_iter(["name"]), key=lambda p: 0)[:0]
        procs = sorted((p.info["name"] for p in psutil.process_iter(["name"]) if p.info.get("name")), key=str.lower)
        s += f" • {len(procs)} processes running"
    except Exception: pass
    return s + ", boss."

def clipboard_get() -> str:
    try:
        if IS_WIN:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"], capture_output=True, text=True, timeout=10)
            return out.stdout.strip() or "(clipboard is empty, boss)"
        if IS_MAC:
            out = subprocess.run(["pbpaste"], capture_output=True, text=True); return out.stdout.strip() or "(empty, boss)"
        out = subprocess.run("xclip -selection clipboard -o 2>/dev/null", shell=True, capture_output=True, text=True)
        return out.stdout.strip() or "(empty — xclip not installed, boss)"
    except Exception:
        return "I couldn't read the clipboard, boss."

def clipboard_set(text: str) -> str:
    try:
        if IS_WIN: subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard"], input=text, capture_output=True, text=True)
        elif IS_MAC: subprocess.run(["pbcopy"], input=text, capture_output=True, text=True)
        else: subprocess.run("xclip -selection clipboard", shell=True, input=text, capture_output=True, text=True)
        return f"Copied to clipboard, boss: {text[:80]}"
    except Exception:
        return "Clipboard copy failed on this system, boss."

def find_file(name: str) -> str:
    roots = [HOME / d for d in ("Downloads", "Documents", "Desktop")]
    needle = name.lower().replace("file", "").strip()
    hits = []
    for root in roots:
        if not root.exists(): continue
        for p in root.rglob("*"):
            if p.is_file() and needle in p.name.lower():
                hits.append(p)
                if len(hits) >= 3: break
        if hits: break
    if not hits: return f"I couldn't find a file matching '{name}' in Downloads/Documents/Desktop, boss."
    return "Found: " + "; ".join(str(h) for h in hits) + ", boss. Say 'open it' to open the first one." if False else \
           "Found: " + "; ".join(str(h) for h in hits) + ", boss."

def open_first_found(name: str) -> str:
    r = find_file(name)
    if r.startswith("Found:"):
        path = r[len("Found: "):].split(";")[0].strip().removesuffix(", boss.")
        try:
            if IS_WIN: os.startfile(path)  # type: ignore
            elif IS_MAC: subprocess.Popen(["open", path])
            else: subprocess.Popen(["xdg-open", path])
            return f"Opening {Path(path).name}, boss."
        except Exception: return f"Found it at {path}, but opening failed, boss."
    return r

def lock_pc():
    if IS_WIN: subprocess.run(["rundll32", "user32.dll,LockWorkStation"])
    elif IS_MAC: subprocess.run(["pmset", "displaysleepnow"])
    else: subprocess.run(["loginctl", "lock-session"], capture_output=True)
    return "Locking your laptop, boss. See you soon."

def power(action: str) -> str:
    if IS_WIN:
        if action == "restart": subprocess.run(["shutdown", "/r", "/t", "5"])
        elif action == "sleep": subprocess.run(["rundll32", "powrprof.dll,SetSuspendState", "0,1,0"])
        else: subprocess.run(["shutdown", "/s", "/t", "5"])
    elif IS_MAC:
        subprocess.run(["sudo", "shutdown", "-h", "now"] if action != "restart" else ["sudo", "shutdown", "-r", "now"])
    else:
        subprocess.run(["shutdown", "-h" if action != "restart" else "-r", "now"])
    return f"Okay boss, {action}ing now. Goodbye!" if action.startswith("shut") else "Okay boss, doing it now. Goodbye for now!"
