#!/usr/bin/env python3
"""SPRITE v2 entry point. Modes:
  (default)      Spider-HUD GUI + voice      --cli / --text   terminal chat
  --voice-only   headless voice loop         --doctor        health check
  --selftest     safe smoke test (opens nothing destructive)
Senior-dev note: this file only wires dependencies; all logic lives in sprite_pkg/."""
import sys, threading, webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sprite_pkg import __version__
from sprite_pkg.config import Config
from sprite_pkg.memory import Memory
from sprite_pkg.brain import Brain
from sprite_pkg.voice import TTS, STT
from sprite_pkg.scheduler import Scheduler
from sprite_pkg.logger import get_logger

log = get_logger("main")

def build():
    cfg = Config.load()
    mem = Memory()
    brain = Brain(cfg, mem)
    tts, stt = TTS(cfg), STT(cfg)
    sched_ref = {}
    def start_scheduler(on_reminder):
        s = Scheduler(mem, on_reminder); s.start(); sched_ref["s"] = s
    return cfg, mem, brain, tts, stt, start_scheduler

def run_cli(brain, tts, start_scheduler):
    print("=" * 64)
    print(f"🕷️  SPRITE v{__version__} — text mode  |  quit to exit")
    print("   Try: open youtube | weather in Delhi | remind me in 10 minutes to stretch")
    print("=" * 64)
    start_scheduler(lambda txt: (print(f"\n⏰ REMINDER, boss: {txt}"), tts.speak(f"Reminder, boss: {txt}", also_print=False)))
    tts.speak("SPRITE v2 online, boss. Type a command — Hinglish bhi chalega.")
    while True:
        try: q = input("\nYOU: ").strip()
        except (EOFError, KeyboardInterrupt): break
        if q.lower() in ("quit", "exit", "bye", "goodbye", "band karo sprite"):
            print("SPRITE: Goodbye boss! 🕷️"); tts.speak("Goodbye boss!"); break
        reply = brain.handle(q)
        print(f"SPRITE: {reply}")
        threading.Thread(target=lambda r=reply: tts.speak(r, also_print=False), daemon=True).start()
    return 0

def run_voice_only(brain, cfg, stt, tts, start_scheduler):
    print("SPRITE voice-only mode. Say 'Hey Sprite ...'  (Ctrl+C to stop)")
    if not stt.available:
        print("Mic library missing — run INSTALL.bat first. Exiting."); return 1
    start_scheduler(lambda txt: tts.speak(f"Reminder, boss: {txt}", also_print=False))
    tts.speak("SPRITE voice mode. Say Hey Sprite, then your command.")
    try:
        while True:
            heard = stt.listen()
            if heard and any(w in heard for w in cfg.wake_words):
                print(f"YOU: {heard}"); tts.speak(brain.handle(heard))
    except KeyboardInterrupt:
        print("\nSPRITE stopped. Goodbye boss.")
    return 0

def run_selftest(brain):
    webbrowser.open = lambda url, **k: True  # never actually open a browser in tests
    tests = ["hey sprite what is the time", "calculate 45 * 3 + 10", "10 km in miles",
             "sprite tell me a joke", "what can you do", "hey sprite shutdown",
             "sprite, youtube kholo", "my name is Aarav", "note: selftest note",
             "remind me to stretch in 25 minutes", "reminders list"]
    for t in tests:
        print(f"YOU: {t}\nSPRITE: {brain.handle(t)}\n")
    print("✅ selftest done.")
    return 0

def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg, mem, brain, tts, stt, start_scheduler = build()
    try:
        if "--doctor" in argv:
            from sprite_pkg.doctor import run_doctor
            return run_doctor(cfg)
        if "--selftest" in argv: return run_selftest(brain)
        if "--cli" in argv or "--text" in argv: return run_cli(brain, tts, start_scheduler)
        if "--voice-only" in argv: return run_voice_only(brain, cfg, stt, tts, start_scheduler)
        # GUI default; fall back to terminal if no display/Tkinter (e.g. headless Linux)
        try:
            from sprite_pkg.gui import run_gui
            if run_gui(brain, cfg, mem, tts, stt, start_scheduler): return 0
        except Exception as e:
            log.warning("GUI failed (%s); falling back to text mode", e)
        print("[SPRITE] No GUI available here — starting text mode instead.")
        return run_cli(brain, tts, start_scheduler)
    finally:
        mem.close()

if __name__ == "__main__":
    raise SystemExit(main())
