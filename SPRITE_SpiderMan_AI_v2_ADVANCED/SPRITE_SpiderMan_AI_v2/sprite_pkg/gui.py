"""Spider-HUD v2 (Tkinter): animated reactor orb (idle/listening/speaking), live system status,
chat bubbles, quick-command grid, mic toggle. Falls back gracefully when a display is unavailable."""
from __future__ import annotations
import math, re, threading
from .logger import get_logger
log = get_logger("gui")

RED, BLUE, DEEP, DARK, SKY, ROSE = "#D90429", "#1D4ED8", "#111E3A", "#0B1226", "#93C5FD", "#FCA5A5"

def run_gui(brain, cfg, memory, tts, stt, start_scheduler):
    try:
        import tkinter as tk
        from tkinter import scrolledtext
    except Exception as e:
        print(f"[SPRITE] GUI unavailable ({e}). Falling back to text mode.")
        return False

    root = tk.Tk()
    root.title("SPRITE v2 — Spider-AI | Spider Protocol")
    root.geometry("1080x680"); root.minsize(820, 540); root.configure(bg=DARK)
    state = {"mode": "idle", "tick": 0}
    tts.on_state = lambda s: root.after(0, lambda: state.update(mode=s))
    stt.on_state = lambda s: root.after(0, lambda: state.update(mode=s))

    # ---- header: animated web-reactor orb ----
    hud = tk.Canvas(root, height=124, bg=DEEP, highlightthickness=0); hud.pack(fill="x")
    def draw_orb():
        state["tick"] += 1
        hud.delete("orb")
        cx, cy = 490, 58
        mode = state["mode"]
        base_r = 34 + (3 * math.sin(state["tick"] / 4) if mode == "speaking" else 1.5 * math.sin(state["tick"] / 8))
        col = RED if mode == "listening" else "#22C55E" if mode == "speaking" else BLUE
        for ring in (base_r + 14, base_r + 24):
            hud.create_oval(cx - ring, cy - ring, cx + ring, cy + ring, outline=col, width=1, tags="orb")
        # web spokes
        for a in range(0, 360, 45):
            x2 = cx + (base_r + 24) * math.cos(math.radians(a + state["tick"] % 45))
            y2 = cy + (base_r + 24) * math.sin(math.radians(a + state["tick"] % 45))
            hud.create_line(cx, cy, x2, y2, fill=col, width=1, tags="orb")
        hud.create_oval(cx - base_r, cy - base_r, cx + base_r, cy + base_r, fill=col, tags="orb")
        hud.create_text(cx, cy, text="S", fill="white", font=("Arial Black", 20, "bold"), tags="orb")
        root.after(120 if mode == "speaking" else 300, draw_orb)
    hud.create_text(490, 108, text="SPRITE v2  •  SPIDER PROTOCOL", fill=SKY, font=("Arial", 9, "bold"))
    draw_orb()

    # ---- status bar ----
    status = tk.Label(root, bg=DEEP, fg=SKY, font=("Consolas", 10), anchor="w", padx=12, pady=5)
    status.pack(fill="x")
    def refresh_status():
        try:
            import psutil
            b = psutil.battery(); cpu = psutil.cpu_percent(interval=0.2); ram = psutil.virtual_memory().percent
            bat = f"Battery {b.percent}% {'(charging)' if b.power_plugged else ''}" if b else "Battery -"
            status.config(text=f"CPU {cpu:.0f}%  •  RAM {ram:.0f}%  •  {bat}  •  Brain: {cfg.llm_provider}  •  Plugins: {', '.join(brain.loaded_plugins) or 'none'}")
        except Exception:
            status.config(text=f"Brain: {cfg.llm_provider}  •  Say: Hey Sprite ...")
        root.after(5000, refresh_status)
    root.after(300, refresh_status)

    # ---- chat ----
    chat = scrolledtext.ScrolledText(root, bg=DEEP, fg="#E5E7EB", insertbackground="white",
                                     font=("Consolas", 11), relief="flat", wrap="word")
    chat.pack(fill="both", expand=True, padx=12, pady=10)
    chat.tag_config("you", foreground=ROSE); chat.tag_config("sprite", foreground=SKY, font=("Consolas", 11, "bold"))
    chat.tag_config("sys", foreground="#9CA3AF", font=("Consolas", 9, "italic"))
    def logmsg(who, text):
        def _do():
            tag = "you" if who == "YOU" else "sprite" if who == "SPRITE" else "sys"
            chat.insert("end", f"{who}: ", tag); chat.insert("end", text + "\n\n"); chat.see("end")
        root.after(0, _do)

    listening = {"on": False}
    def do_command(text):
        reply = brain.handle(text)
        logmsg("SPRITE", reply)
        threading.Thread(target=lambda: tts.speak(reply, also_print=False), daemon=True).start()

    def voice_loop():
        logmsg("SPRITE", "Voice mode ON, boss. Say 'Hey Sprite ...' — Hinglish bhi chalega: 'Sprite, YouTube kholo'.")
        tts.speak("Voice mode on, boss.")
        while listening["on"]:
            logmsg("SYSTEM", "Listening...")
            heard = stt.listen(timeout=6, phrase_time=6) if stt.available else ""
            if not heard:
                if not stt.available:
                    logmsg("SPRITE", "Mic library missing, boss — run INSTALL.bat. Typing still works!")
                    listening["on"] = False; root.after(0, lambda: mic_btn.config(text="🎤 MIC OFF")); break
                continue
            logmsg("YOU", heard)
            txt = heard
            has_wake = any(w in txt for w in cfg.wake_words)
            for w in sorted(cfg.wake_words, key=len, reverse=True):
                txt = re.sub(rf"\b{re.escape(w)}\b", "", txt).strip(" ,.!?")
            if has_wake and not txt:
                logmsg("SPRITE", "Yes boss?"); tts.speak("Yes boss?", also_print=False)
                txt = stt.listen(timeout=6, phrase_time=8); logmsg("YOU", txt or "(didn't catch that)")
            if txt and (has_wake or any(k in txt for k in ["open", "khol", "play", "chalao", "search", "dhundo", "screenshot", "volume", "time", "note", "yaad", "calculate", "weather", "mausam"])):
                do_command(txt)

    def toggle_mic():
        if listening["on"]:
            listening["on"] = False; mic_btn.config(text="🎤 MIC OFF"); logmsg("SPRITE", "Voice mode off, boss.")
        else:
            listening["on"] = True; mic_btn.config(text="🔴 MIC ON — tap to stop")
            threading.Thread(target=voice_loop, daemon=True).start()

    def send():
        t = entry.get().strip()
        if not t: return
        entry.delete(0, "end"); logmsg("YOU", t)
        threading.Thread(target=lambda: do_command(t), daemon=True).start()

    def quick(cmd):
        logmsg("YOU", cmd); threading.Thread(target=lambda: do_command(cmd), daemon=True).start()

    bar = tk.Frame(root, bg=DARK); bar.pack(fill="x", padx=12, pady=(0, 6))
    mic_btn = tk.Button(bar, text="🎤 MIC OFF", bg=RED, fg="white", activebackground="#EF4444",
                        font=("Arial", 11, "bold"), relief="flat", padx=14, pady=8, cursor="hand2", command=toggle_mic)
    mic_btn.pack(side="left", padx=(0, 8))
    entry = tk.Entry(bar, bg=DEEP, fg="white", insertbackground="white", font=("Arial", 12), relief="flat")
    entry.pack(side="left", fill="x", expand=True, ipady=8); entry.bind("<Return>", lambda e: send())
    tk.Button(bar, text="SEND ➤", bg=BLUE, fg="white", font=("Arial", 11, "bold"), relief="flat",
              padx=16, pady=8, cursor="hand2", command=send).pack(side="left", padx=8)

    chips = tk.Frame(root, bg=DARK); chips.pack(fill="x", padx=12, pady=(0, 12))
    for label, cmd in [("▶ YouTube", "open youtube"), ("🎵 Lofi", "play lofi music"),
                       ("📸 Screenshot", "take a screenshot"), ("🔊 Volume+", "volume up"),
                       ("☀️ Brightness", "brightness up"), ("⏰ Remind me", "remind me to stretch in 25 minutes"),
                       ("🧮 Calculate", "calculate 128 * 46 + 7"), ("🌦 Weather", "weather in Delhi"),
                       ("📋 Clipboard", "read clipboard"), ("🔒 Lock", "lock my laptop"),
                       ("❓ Powers", "what can you do")]:
        tk.Button(chips, text=label, bg=DEEP, fg="#DBEAFE", activebackground=BLUE, font=("Arial", 9, "bold"),
                  relief="flat", padx=9, pady=6, cursor="hand2", command=lambda c=cmd: quick(c)).pack(side="left", padx=3)

    name = memory.get_pref("user_name")
    greeting = f"With great power comes great responsibility{' ' + name if name else ''}, boss. SPRITE v2 online — voice, memory, reminders & routines ready."
    chat.insert("end", f"SPRITE: {greeting}\n\n", "sprite")
    threading.Thread(target=lambda: tts.speak(greeting, also_print=False), daemon=True).start()
    start_scheduler(lambda txt: (logmsg("SPRITE", f"⏰ Reminder, boss: {txt}"),
                                 threading.Thread(target=lambda: tts.speak(f"Reminder, boss: {txt}", also_print=False), daemon=True).start()))
    root.mainloop()
    return True
