#!/usr/bin/env python3
"""
🕷️  SPRITE — Spider-Man Themed Local AI Assistant  🕷️
Smart Personal Robotic Intelligence Task Executor

A JARVIS / Alexa-style local assistant for YOUR laptop.
- Voice control (say "Hey Sprite")
- Type commands in the Spider-HUD window too
- Open apps & websites, screenshots, volume, lock PC, notes, search...
- Optional LOCAL brain: Ollama (llama3.2) — runs 100% on your laptop, no cloud needed
- Works on Windows (best), macOS & Linux

Made for you. No account. No subscription. Your AI, your laptop.
"""

import json, os, platform, random, re, subprocess, sys, threading, time, webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus

BASE = Path(__file__).resolve().parent
CONFIG_FILE = BASE / "config.json"
NOTES_FILE = BASE / "sprite_notes.txt"

# ---------------- CONFIG ----------------
DEFAULT_CONFIG = {
    "assistant_name": "SPRITE",
    "hero_name": "Sprite, the Spider-AI",
    "codename": "Spider Protocol",
    "wake_words": ["sprite", "spider", "hey sprite", "ok sprite"],
    "voice_rate": 175,
    "voice_id_contains": "",
    "ollama_enabled": True,
    "ollama_url": "http://localhost:11434/api/generate",
    "ollama_model": "llama3.2",
    "browser": "default",
    "apps": {
        "youtube": "https://www.youtube.com",
        "google": "https://www.google.com",
        "gmail": "https://mail.google.com",
        "whatsapp": "https://web.whatsapp.com",
        "instagram": "https://www.instagram.com",
        "spotify web": "https://open.spotify.com",
        "chatgpt": "https://chatgpt.com",
        "notepad": "notepad",
        "calculator": "calc",
        "paint": "mspaint",
        "file explorer": "explorer",
        "task manager": "taskmgr",
        "chrome": "chrome",
        "edge": "msedge",
        "code": "code",
        "vs code": "code",
        "terminal": "cmd",
        "settings": "ms-settings:"
    }
}

def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception as e:
            print(f"[SPRITE] config.json error ({e}), using defaults.")
    return cfg

CONFIG = load_config()
IS_WIN = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"

# ---------------- VOICE OUT (TTS) ----------------
_tts_engine = None
_tts_lock = threading.Lock()

def speak(text, also_print=True, gui_callback=None):
    if also_print:
        print(f"🕷️ SPRITE: {text}")
    if gui_callback:
        try: gui_callback(text)
        except Exception: pass
    global _tts_engine
    try:
        with _tts_lock:
            if _tts_engine is None:
                import pyttsx3
                _tts_engine = pyttsx3.init()
                _tts_engine.setProperty("rate", int(CONFIG.get("voice_rate", 175)))
                wanted = str(CONFIG.get("voice_id_contains", "")).lower()
                if wanted:
                    for v in _tts_engine.getProperty("voices"):
                        if wanted in v.id.lower() or wanted in v.name.lower():
                            _tts_engine.setProperty("voice", v.id); break
            _tts_engine.say(text)
            _tts_engine.runAndWait()
    except Exception:
        # Windows SAPI fallback, then silent (text/GUI still works)
        if IS_WIN:
            try:
                subprocess.Popen(["powershell", "-NoProfile", "-Command",
                    f"Add-Type -AssemblyName System.Speech; "
                    f"(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{text.replace(chr(39), chr(39)+chr(39))}')"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass

# ---------------- VOICE IN (STT) ----------------
def listen_once(timeout=6, phrase_time=8):
    """Returns recognised text or '' . Needs a mic + SpeechRecognition + PyAudio."""
    try:
        import speech_recognition as sr
    except Exception:
        return ""
    try:
        r = sr.Recognizer()
        r.pause_threshold = 0.8
        with sr.Microphone() as mic:
            r.adjust_for_ambient_noise(mic, duration=0.6)
            audio = r.listen(mic, timeout=timeout, phrase_time_limit=phrase_time)
        try:
            return r.recognize_google(audio).lower()  # free; needs internet
        except Exception:
            return ""
    except Exception:
        return ""

# ---------------- LOCAL BRAIN (Ollama, optional) ----------------
def ask_ollama(prompt):
    if not CONFIG.get("ollama_enabled"):
        return None
    try:
        import urllib.request
        payload = json.dumps({
            "model": CONFIG.get("ollama_model", "llama3.2"),
            "prompt": f"You are SPRITE, a friendly Spider-Man themed JARVIS-style assistant on the user's laptop. "
                      f"Answer briefly and helpfully in 2-4 sentences.\nUser: {prompt}",
            "stream": False
        }).encode()
        req = urllib.request.Request(CONFIG["ollama_url"], data=payload,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode())
            txt = (data.get("response") or "").strip()
            return txt or None
    except Exception:
        return None

def offline_brain(q):
    """Simple built-in brain so SPRITE always answers, even offline."""
    ql = q.lower()
    if any(w in ql for w in ["who are you", "your name"]):
        return ("I'm SPRITE — Smart Personal Robotic Intelligence Task Executor. "
                "Your friendly Spider-Man themed local AI. I control your laptop by voice, like JARVIS.")
    if "spider-man" in ql or "spiderman" in ql or "spider man" in ql:
        return ("Spider-Man is Peter Parker — bitten by a radioactive spider, he got super strength, "
                "wall-crawling and spider-sense. His motto: with great power comes great responsibility. "
                "That's my motto too, boss — I use my power to help YOU.")
    if "what can you do" in ql or "help" in ql:
        return ("Try: 'open YouTube', 'open notepad', 'take a screenshot', 'volume up', "
                "'what is the time', 'search for cricket news', 'play lofi music', 'lock my laptop', "
                "'note: buy milk', or just chat with me. Say 'commands' for the full list.")
    if "how are you" in ql:
        return "Feeling super, boss! Webs loaded, systems swinging. How can I help you today?"
    if "thank" in ql:
        return "Anytime, hero. That's what I'm here for."
    if "joke" in ql:
        return random.choice([
            "Why did Spider-Man go to school? To improve his web-site!",
            "I told my computer I needed a break... now it won't stop sending me Kit Kat ads.",
            "Why do spiders make good programmers? They love the web!",
            "Peter Parker went to get coffee. Now he's a latte-loving web-slinger... okay that one stuck to the wall."])
    return None

# ---------------- SYSTEM HELPERS ----------------
def open_target(target):
    url = target if target.startswith(("http://", "https://")) else None
    if url:
        webbrowser.open(url); return f"Opening {target} for you, boss."
    # app name via config
    cmd = CONFIG.get("apps", {}).get(target.lower(), target)
    if str(cmd).startswith(("http://", "https://")):
        webbrowser.open(cmd); return f"Opening {target} for you, boss."
    if IS_WIN:
        try:
            if cmd.endswith(":") or "://" in str(cmd):
                os.startfile(cmd)  # type: ignore
            else:
                subprocess.Popen(str(cmd), shell=True)
            return f"Opening {target} for you, boss."
        except Exception:
            try: os.startfile(cmd)  # type: ignore
            except Exception: pass
            return f"I tried to open {target}, boss. If it didn't open, check its name in config.json."
    elif IS_MAC:
        subprocess.Popen(["open", "-a", str(cmd) if not str(cmd).startswith("http") else str(cmd)])
        return f"Opening {target} for you, boss."
    else:
        subprocess.Popen(f"{cmd} >/dev/null 2>&1 &", shell=True)
        return f"Opening {target} for you, boss."

def close_app(name):
    if not IS_WIN:
        subprocess.run(["pkill", "-f", name], capture_output=True)
        return f"Closing {name}, boss."
    exe = {"chrome": "chrome.exe", "notepad": "notepad.exe", "calculator": "CalculatorApp.exe",
           "paint": "mspaint.exe", "spotify": "Spotify.exe", "vs code": "Code.exe", "code": "Code.exe"}.get(name.lower(), name)
    subprocess.run(["taskkill", "/IM", exe, "/F"], capture_output=True)
    return f"Closed {name}, boss. Swinging on."

def screenshot():
    path = BASE / f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    try:
        from PIL import ImageGrab
        ImageGrab.grab().save(path)
    except Exception:
        try:
            import pyautogui; pyautogui.screenshot(str(path))
        except Exception:
            return "Sorry boss, screenshot needs Pillow. Run INSTALL.bat once, then try again."
    return f"Screenshot saved as {path.name} in the SPRITE folder, boss."

def set_volume(level):  # +10 / -10 / 0=mute toggle-ish
    try:
        if IS_WIN:
            # pycaw if installed (INSTALL.bat installs it on Windows)
            from pycaw.pycaw import AudioUtilities, Constant
            from ctypes import cast, POINTER
            from comtypes import CLSCTX_ALL  # type: ignore
            speakers = AudioUtilities.GetSpeakers()
            interface = speakers.Activate(Constant.IID_IAudioEndpointVolume, CLSCTX_ALL, None)
            vol = cast(interface, POINTER(Constant.IAudioEndpointVolume))
            cur = vol.GetMasterVolumeLevelScalar()
            new = max(0.0, min(1.0, cur + level/100.0)) if level != 0 else (0.0 if cur > 0 else 0.5)
            vol.SetMasterVolumeLevelScalar(new, None)
            return f"Volume is now {int(new*100)} percent, boss."
        elif IS_MAC:
            subprocess.run(["osascript", "-e", f"set volume {'muted' if level==0 else 'output volume'}"])
            return "Volume adjusted, boss."
        else:
            subprocess.run(f"amixer -D pulse sset Master {level:+d}% >/dev/null 2>&1", shell=True)
            return "Volume adjusted, boss."
    except Exception:
        return ("Boss, volume control needs the Windows audio library. "
                "Run INSTALL.bat, then try again — or use your keyboard volume keys.")

def battery_info():
    try:
        import psutil
        b = psutil.battery()
        if b:
            plug = "plugged in" if b.power_plugged else "on battery"
            return f"Battery is at {b.percent} percent, {plug}. About {round(b.secsleft/3600,1)} hours left" + ("." if b.power_plugged or b.secsleft<0 else ".")
    except Exception:
        pass
    return "I can't read the battery on this system right now, boss."

def system_info():
    return (f"I'm running on {platform.system()} {platform.release()} ({platform.machine()}), "
            f"Python {platform.python_version()}. CPU count: {os.cpu_count()}.")

def run_powershell(cmd):
    subprocess.Popen(["powershell", "-NoProfile", "-Command", cmd],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

CONFIRM_WORDS = ("confirm", "yes do it", "are you sure i confirm")

# ---------------- COMMAND BRAIN ----------------
def handle_command(raw, gui_say=None, confirm=False):
    """Returns a text reply. gui_say(text) lets the GUI print SPRITE's line live."""
    q = (raw or "").strip()
    if not q:
        return "Yes boss? I'm listening."
    ql = q.lower()
    # strip wake words
    for w in sorted(CONFIG.get("wake_words", []), key=len, reverse=True):
        ql = re.sub(rf"\b{re.escape(w)}\b", "", ql).strip(" ,.!?")
    ql = ql.strip()
    if not ql:
        return "Yes boss? I'm listening. Tell me what to do."

    def has(*words): return any(w in ql for w in words)

    # --- time / date ---
    if has("what time", "the time", "current time"):
        return f"The time is {datetime.now().strftime('%I:%M %p')}, boss."
    if has("what date", "today's date", "date today", "what day"):
        now = datetime.now()
        return f"Today is {now.strftime('%A')}, {now.strftime('%d %B %Y')}, boss."
    if has("battery", "battery status"):
        return battery_info()
    if has("system info", "your system", "about this laptop", "this laptop"):
        return system_info()

    # --- notes ---
    if ql.startswith(("note:", "note ", "remember:", "remember ")) or has("take a note", "write a note"):
        note = re.sub(r"^(note:|remember:|take a note|write a note)\s*", "", q, flags=re.I).strip()
        note = ql if note == q else note
        with NOTES_FILE.open("a", encoding="utf-8") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M}] {note}\n")
        return f"Noted, boss: {note}"
    if has("read my notes", "show notes", "my notes"):
        if NOTES_FILE.exists() and NOTES_FILE.read_text(encoding="utf-8").strip():
            lines = NOTES_FILE.read_text(encoding="utf-8").strip().splitlines()[-5:]
            return "Your last notes, boss: " + " | ".join(lines)
        return "No notes yet, boss. Say 'note: ' followed by your note to add one."
    if has("clear notes", "delete notes"):
        NOTES_FILE.write_text("", encoding="utf-8")
        return "All notes cleared, boss. Fresh web, fresh start."

    # --- screenshot / camera ---
    if has("screenshot", "screen shot", "capture screen"):
        return screenshot()
    if has("open camera", "take a photo", "camera"):
        return open_target("camera") if "camera" in CONFIG.get("apps", {}) else \
            ("Opening your camera app, boss." if (open_target("microsoft.windows.camera:") or True) else "Camera not found, boss.")

    # --- volume ---
    if has("volume up", "increase volume", "louder"):
        return set_volume(+15)
    if has("volume down", "decrease volume", "quieter", "lower volume"):
        return set_volume(-15)
    if has("mute", "unmute", "volume mute"):
        return set_volume(0)

    # --- power (needs confirm) ---
    if has("lock") and has("laptop", "pc", "computer", "screen", "lock"):
        if IS_WIN: run_powershell("rundll32 user32.dll,LockWorkStation")
        elif IS_MAC: subprocess.run(["pmset", "displaysleepnow"])
        else: subprocess.run(["loginctl", "lock-session"], capture_output=True)
        return "Locking your laptop, boss. See you soon."
    if has("shutdown", "shut down", "restart", "reboot", "sleep"):
        if not confirm:
            return "⚠️ Boss, that's a power command. Say it again with 'confirm' — e.g. 'sprite shutdown confirm' — and I'll do it."
        if IS_WIN:
            if has("restart", "reboot"): subprocess.run(["shutdown", "/r", "/t", "5"])
            elif has("sleep"): run_powershell("(New-Object -ComObject Shell.Application).ToggleDesktop(); [System.Windows.Forms.SendKeys]::SendWait('%{F4}')" if False else "rundll32 powrprof.dll,SetSuspendState 0,1,0")
            else: subprocess.run(["shutdown", "/s", "/t", "5"])
        elif IS_MAC:
            subprocess.run(["sudo", "shutdown", "-h", "now"] if has("shutdown") else ["sudo", "shutdown", "-r", "now"])
        else:
            subprocess.run(["shutdown", "-h" if has("shutdown") else "-r", "now"])
        return "Okay boss, doing it now. Goodbye for now!"

    # --- close app ---
    m = re.search(r"close (.+)", ql)
    if m and not has("close my eyes"):
        return close_app(m.group(1).strip())

    # --- fun / small talk (before play/search so 'tell me a joke' isn't hijacked) ---
    if has("how are you"):
        return offline_brain(ql)
    if has("joke"):
        return offline_brain(ql)
    if has("motivate", "motivation", "inspire me"):
        return random.choice([
            "Every hero was once a beginner who refused to give up. Swing on, boss.",
            "Peter Parker failed, fell, got back up — every single time. So will you.",
            "Great power, great responsibility... and great effort beats talent when talent won't work hard."])
    if has("commands", "what can you do", "your powers"):
        return ("My powers, boss: open apps/websites ('open YouTube'), "
                "play music ('play lofi'), search ('search for cricket'), screenshot, volume up/down/mute, "
                "'note: ...' to remember things, 'lock my laptop', time/date, battery, jokes, "
                "and chat. Power commands like shutdown need the word 'confirm'.")
    if re.match(r"^(hi|hello|hey|namaste)\b", ql):
        return "Hey boss! SPRITE here, ready to swing into action. What shall we do?"

    # --- play music / youtube search ---
    m = re.search(r"(?:play|search youtube for|youtube search for)\s+(.+)", ql)
    if m:
        query = m.group(1).strip()
        if query in ("music", "a song", "song", "lofi", "lo-fi", "lofi music", "lo-fi music") or "lofi" in query:
            webbrowser.open("https://www.youtube.com/results?search_query=lofi+beats+to+relax+study")
            return "Playing lo-fi beats for you on YouTube, boss. Chill mode on."
        webbrowser.open(f"https://www.youtube.com/results?search_query={quote_plus(query)}")
        return f"Playing '{query}' on YouTube, boss."

    # --- web search (must be before generic open) ---
    m = re.search(r"(?:search for|search|google|look up)\s+(.+)", ql)
    if m:
        query = m.group(1).strip().removeprefix("for ").strip()
        webbrowser.open(f"https://www.google.com/search?q={quote_plus(query)}")
        return f"Searching Google for '{query}', boss. Opening it in your browser now."

    # --- open app / website ---
    apps = CONFIG.get("apps", {})
    m = re.search(r"(?:open|launch|start|go to|visit)\s+(.+)", ql)
    if m:
        target = m.group(1).strip()
        # trim polite tails
        target = re.sub(r"\s+(please|now|for me)$", "", target)
        if target in apps or " " in target or target.isalpha():
            return open_target(target)
        return open_target(f"https://www.google.com/search?q={quote_plus(target)}")

    if ql in apps:
        return open_target(ql)

    # --- local AI brain (Ollama) then offline brain ---
    llm = ask_ollama(q)
    if llm:
        return llm
    ob = offline_brain(q)
    if ob:
        return ob
    return ("Hmm, boss — I'm a local AI, so I understood that as a chat, but my offline brain is small. "
            "For full smart answers, install Ollama (see README) — or try a command like "
            "'open YouTube', 'search for ...', or 'play music' and I'll swing right on it.")

def is_confirmed(raw):
    ql = raw.lower()
    return ("confirm" in ql) or (ql.rstrip().endswith(" yes") and has_power_word(ql))

def has_power_word(ql):
    return any(w in ql for w in ["shutdown", "shut down", "restart", "reboot"])

# ---------------- GUI (Spider-HUD, Spider-Man theme) ----------------
def run_gui():
    import tkinter as tk
    from tkinter import scrolledtext

    RED, BLUE, DARK, DEEP = "#D90429", "#1D4ED8", "#0B1226", "#111E3A"

    root = tk.Tk()
    root.title("🕷️ SPRITE — Spider-AI  |  Spider Protocol")
    root.geometry("980x640")
    root.minsize(760, 520)
    root.configure(bg=DARK)
    try: root.iconbitmap(BASE / "sprite.ico")
    except Exception: pass

    # header with web HUD canvas
    hud = tk.Canvas(root, height=110, bg=DEEP, highlightthickness=0)
    hud.pack(fill="x")
    W = 980
    for r in (40, 70, 100, 130):
        hud.create_oval(W/2-r*2.2, 55-r, W/2+r*2.2, 55+r, outline=RED, width=1)
    for a in range(0, 360, 30):
        import math
        x2 = W/2 + 290*math.cos(math.radians(a)); y2 = 55 + 140*math.sin(math.radians(a))
        hud.create_line(W/2, 55, x2, y2, fill=RED, width=1)
    hud.create_text(W/2, 42, text="🕷️  S P R I T E", fill="white",
                    font=("Arial Black", 26, "bold"))
    hud.create_text(W/2, 74, text="Smart Personal Robotic Intelligence Task Executor  •  SPIDER PROTOCOL",
                    fill="#93C5FD", font=("Arial", 10, "bold"))
    hud.create_text(W/2, 94, text="Say:  “Hey Sprite, open YouTube”   •   or type below   •   100% on your laptop",
                    fill="#FCA5A5", font=("Arial", 9, "italic"))

    chat = scrolledtext.ScrolledText(root, bg=DEEP, fg="#E5E7EB", insertbackground="white",
                                     font=("Consolas", 11), relief="flat", wrap="word")
    chat.pack(fill="both", expand=True, padx=12, pady=10)
    chat.tag_config("you", foreground="#FCA5A5")
    chat.tag_config("sprite", foreground="#93C5FD", font=("Consolas", 11, "bold"))
    chat.tag_config("sys", foreground="#9CA3AF", font=("Consolas", 9, "italic"))
    chat.insert("end", "🕷️ SPRITE online, boss. Mic on = I listen for tasks. "
              "Try the MIC button, or type a command below.\n\n", "sys")

    def log(who, text):
        def _do():
            tag = "you" if who == "YOU" else ("sprite" if who == "SPRITE" else "sys")
            chat.insert("end", f"{who}: ", tag)
            chat.insert("end", text + "\n\n")
            chat.see("end")
        root.after(0, _do)

    listening = {"on": False}

    def do_command(text):
        confirm = "confirm" in text.lower()
        clean = text.lower().replace("confirm", "").strip()
        reply = handle_command(clean, confirm=confirm)
        log("SPRITE", reply)
        threading.Thread(target=lambda: speak(reply, also_print=False), daemon=True).start()
        return reply

    def voice_loop():
        log("SPRITE", "Voice mode ON, boss. Say 'Hey Sprite ...' — e.g. 'Hey Sprite, open YouTube'.")
        speak("Voice mode on, boss. Say Hey Sprite, then your command.")
        while listening["on"]:
            log("SYSTEM", "🎤 Listening for 'Hey Sprite'...")
            heard = listen_once(timeout=6, phrase_time=6)
            if not heard:
                if not listening["on"]: break
                continue
            log("YOU", heard)
            if any(w in heard for w in CONFIG.get("wake_words", ["sprite"])):
                cmd = heard
                for w in sorted(CONFIG.get("wake_words", []), key=len, reverse=True):
                    cmd = re.sub(rf"\b{re.escape(w)}\b", "", cmd).strip(" ,.!?")
                if not cmd:  # wake word only -> listen for the actual command now
                    log("SPRITE", "Yes boss? I'm listening...")
                    speak("Yes boss?")
                    cmd = listen_once(timeout=6, phrase_time=8)
                    log("YOU", cmd or "(didn't catch that)")
                if cmd:
                    do_command(cmd)
            else:
                # direct command without wake word, only if it looks like a command
                if any(k in heard for k in ["open ", "play ", "search", "screenshot", "volume", "time", "note"]):
                    do_command(heard)

    def toggle_mic():
        if listening["on"]:
            listening["on"] = False
            mic_btn.config(text="🎤  MIC OFF")
            log("SPRITE", "Voice mode off, boss. I'm still here when you type.")
        else:
            listening["on"] = True
            mic_btn.config(text="🔴  MIC ON — tap to stop")
            threading.Thread(target=voice_loop, daemon=True).start()

    def send():
        text = entry.get().strip()
        if not text: return
        entry.delete(0, "end")
        log("YOU", text)
        threading.Thread(target=lambda: do_command(text), daemon=True).start()

    def quick(cmd):
        log("YOU", cmd); threading.Thread(target=lambda: do_command(cmd), daemon=True).start()

    bar = tk.Frame(root, bg=DARK); bar.pack(fill="x", padx=12, pady=(0, 6))
    mic_btn = tk.Button(bar, text="🎤  MIC OFF", bg=RED, fg="white", activebackground="#EF4444",
                        font=("Arial", 11, "bold"), relief="flat", padx=14, pady=8, cursor="hand2", command=toggle_mic)
    mic_btn.pack(side="left", padx=(0, 8))
    entry = tk.Entry(bar, bg=DEEP, fg="white", insertbackground="white",
                     font=("Arial", 12), relief="flat")
    entry.pack(side="left", fill="x", expand=True, ipady=8)
    entry.bind("<Return>", lambda e: send())
    tk.Button(bar, text="SEND ➤", bg=BLUE, fg="white", font=("Arial", 11, "bold"),
              relief="flat", padx=16, pady=8, cursor="hand2", command=send).pack(side="left", padx=8)

    chips = tk.Frame(root, bg=DARK); chips.pack(fill="x", padx=12, pady=(0, 12))
    for label, cmd in [("▶ Open YouTube", "open youtube"), ("🎵 Play lofi", "play lofi music"),
                       ("📸 Screenshot", "take a screenshot"), ("🔊 Volume up", "volume up"),
                       ("⏰ Time", "what is the time"), ("🔒 Lock laptop", "lock my laptop"),
                       ("❓ Commands", "what can you do"), ("😄 Joke", "tell me a joke")]:
        tk.Button(chips, text=label, bg=DEEP, fg="#DBEAFE", activebackground=BLUE,
                  font=("Arial", 9, "bold"), relief="flat", padx=10, pady=6, cursor="hand2",
                  command=lambda c=cmd: quick(c)).pack(side="left", padx=3)

    greeting = f"With great power comes great responsibility, boss. How can {CONFIG['assistant_name']} help today?"
    chat.insert("end", f"SPRITE: {greeting}\n\n", "sprite")
    threading.Thread(target=lambda: speak(greeting, also_print=False), daemon=True).start()
    root.mainloop()

# ---------------- CLI / TEXT MODE ----------------
def run_cli():
    print("=" * 62)
    print("🕷️  SPRITE — Spider-AI  (text mode)")
    print("   Type a command, or 'quit'.  Try: open youtube | play lofi music | commands")
    print("=" * 62)
    speak("SPRITE online, boss. Type a command, or run without --cli for voice + GUI.")
    while True:
        try: q = input("\nYOU: ").strip()
        except (EOFError, KeyboardInterrupt): break
        if q.lower() in ("quit", "exit", "bye", "goodbye"): 
            print("SPRITE: Goodbye boss! 🕷️"); speak("Goodbye boss!"); break
        reply = handle_command(q, confirm="confirm" in q.lower())
        print(f"SPRITE: {reply}")
        threading.Thread(target=lambda r=reply: speak(r, also_print=False), daemon=True).start()

def selftest():
    tests = ["hey sprite what is the time", "open youtube", "play lofi music",
             "sprite tell me a joke", "search for cricket news", "what can you do",
             "hey sprite shutdown", "note: test note from selftest"]
    for t in tests:
        print(f"\nYOU: {t}\nSPRITE: {handle_command(t)}")
    print("\n✅ SPRITE self-test done (no screenshot/volume/shutdown was actually executed in tests above except notes).")
    print("Note: 'open/play/search' tests above DO open your browser — that's expected.")

if __name__ == "__main__":
    args = sys.argv[1:]
    if "--selftest" in args:
        selftest()
    elif "--cli" in args or "--text" in args:
        run_cli()
    elif "--voice-only" in args:
        # headless voice loop (no GUI)
        speak("SPRITE voice mode. Say Hey Sprite, then your command. Press Ctrl+C to stop.")
        try:
            while True:
                heard = listen_once()
                if heard and "sprite" in heard:
                    print(f"YOU: {heard}")
                    reply = handle_command(heard, confirm="confirm" in heard)
                    speak(reply)
        except KeyboardInterrupt:
            print("\nSPRITE stopped. Goodbye boss.")
    else:
        run_gui()
