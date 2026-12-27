"""`sprite_ai.py --doctor` — checks Python, libs, mic, TTS, Ollama, config, plugins; prints fix hints."""
import importlib, platform, sys
from pathlib import Path
from .config import Config, BASE
from .logger import get_logger
log = get_logger("doctor")

def run_doctor(cfg: Config) -> int:
    ok = True
    def line(name, good, hint=""):
        nonlocal ok
        ok = ok and good
        print(f"  {'[OK] ' if good else '[!!] '} {name}" + (f"  -> {hint}" if hint and not good else ""))
        return good
    print("🕷️ SPRITE v2 Doctor — Spider Protocol health check\n")
    line(f"Python {platform.python_version()} (>=3.10)", sys.version_info >= (3, 10), "install Python 3.11+ from python.org")
    line("config.json loads", True, "")
    line(f"config.json path: {BASE/'config.json'}", (BASE/'config.json').exists(), "copy the sample config.json from the zip")
    for mod, purpose in [("tkinter", "Spider-HUD window"), ("PIL", "screenshots"), ("psutil", "battery/CPU/RAM")]:
        try: importlib.import_module(mod); line(f"{mod} ({purpose})", True)
        except Exception: line(f"{mod} ({purpose})", False, "run INSTALL.bat")
    for mod, purpose in [("pyttsx3", "voice speaking"), ("speech_recognition", "voice listening"), ("pypyaudio", "mic (aka PyAudio)")]:
        try: importlib.import_module(mod.replace("pypyaudio", "pyaudio")); line(f"{mod} ({purpose})", True)
        except Exception: line(f"{mod} ({purpose})", False, "run INSTALL.bat (PyAudio sometimes needs a retry)")
    try:
        import speech_recognition as sr
        devs = sr.Microphone.list_microphone_names()
        line(f"Microphone found ({len(devs)} device(s))", len(devs) > 0, "plug a mic / allow mic permission in Windows settings")
    except Exception as e:
        line("Microphone check", False, f"{e} — text mode still works (START_TEXT_MODE.bat)")
    # Ollama reachability (2s, non-fatal: offline brain still works)
    import urllib.request
    try:
        with urllib.request.urlopen(cfg.ollama_url.replace("/api/generate", "/api/tags"), timeout=2) as r: r.read()
        line(f"Ollama local brain ({cfg.ollama_model})", True)
    except Exception:
        print(f"  [--] Ollama local brain            -> optional: install from ollama.com, then: ollama pull {cfg.ollama_model}")
    from .plugins import load_plugins
    _, loaded = load_plugins(cfg.plugins_enabled)
    line(f"Plugins loaded: {loaded or 'none'}", True)
    print("\n" + ("✅ SPRITE is healthy, boss. Swing on!" if ok else "⚠️ Some checks failed above — follow the hints, then run --doctor again."))
    return 0 if ok else 1
