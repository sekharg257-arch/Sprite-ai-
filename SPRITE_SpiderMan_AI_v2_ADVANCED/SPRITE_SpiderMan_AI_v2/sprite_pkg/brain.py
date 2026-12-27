"""Brain v2: orchestrates NLU -> actions -> plugins -> local LLM -> offline brain.
Keeps conversational context (pending confirmations, last search/play/find) and long-term memory."""
from __future__ import annotations
import re, random, webbrowser
from datetime import datetime
from urllib.parse import quote_plus
from . import actions
from .calculator import calculate, extract_math, convert
from .llm import ask_llm, offline_brain
from .logger import get_logger
from .nlu import strip_wake, normalize_synonyms, fuzzy_app, parse_reminder
from .plugins import load_plugins

log = get_logger("brain")

HELP = ("My v2 powers, boss: 'open YouTube/notepad/chrome' • 'play lofi music' • 'search for cricket' • "
        "screenshot • 'volume up/down' or 'set volume to 40' • 'brightness up' • 'wifi status' • "
        "'cpu ram report' • 'battery' • 'note: ...' / 'read my notes' • "
        "'remind me to call mom in 10 minutes' / 'reminders list' • "
        "'calculate 45 * 3 + 2' • '10 km in miles' • 'copy hello to clipboard' / 'read clipboard' • "
        "'find my resume file' • 'weather in Delhi' • routines: 'morning routine', 'movie mode', 'study mode' • "
        "'my name is Aarav' so I remember you • jokes, chat, and power commands need 'confirm'.")

class Brain:
    def __init__(self, cfg, memory):
        self.cfg, self.memory = cfg, memory
        self.pending = None          # (label, callable()->str) awaiting yes/no
        self.last_play = None
        self.last_find = None
        self.plugin_commands, self.loaded_plugins = load_plugins(cfg.plugins_enabled)
        if self.loaded_plugins: log.info("plugins loaded: %s", self.loaded_plugins)

    # ---------- entry ----------
    def handle(self, raw: str) -> str:
        text_in = (raw or "").strip()
        if not text_in: return "Yes boss? I'm listening."
        q = normalize_synonyms(strip_wake(text_in, self.cfg.wake_words))
        self.memory.log("user", text_in)
        reply = self._dispatch(q, text_in)
        self.memory.log("assistant", reply)
        return reply

    def _dispatch(self, ql: str, raw: str) -> str:
        def has(*w): return any(x in ql for x in w)

        # --- follow-ups / confirmations ---
        if self.pending and ql in ("yes", "confirm", "haan", "han", "yep", "do it", "ok do it"):
            label, fn = self.pending; self.pending = None
            return fn()
        if self.pending and ql in ("no", "cancel", "nahi", "mat karo"):
            self.pending = None; return "Cancelled, boss. No worries."
        if has("phir se chalao", "play it again", "play again") and self.last_play:
            return self._play(self.last_play)
        if ql in ("open it", "open karo it") and self.last_find:
            return actions.open_first_found(self.last_find)

        # --- remember name / pref ---
        m = re.search(r"(?:my name is|mera naam|meri naam hai|call me)\s+([a-zA-Z]+)", raw, re.I)
        if m:
            name = m.group(1).capitalize(); self.memory.set_pref("user_name", name)
            return f"Nice to meet you, {name}! I'll remember that, boss."

        # --- calculator & conversion (before generic 'what is') ---
        if extract_math(ql): return calculate(ql)
        conv = convert(ql)
        if conv: return conv

        # --- reminders ---
        if has("remind", "yaad dilao", "reminder"):
            if has("list", "pending", "show"):
                pend = self.memory.pending_reminders()
                if not pend: return "No pending reminders, boss. Say 'remind me to ... in 10 minutes' to add one."
                return "Your reminders, boss: " + "; ".join(
                    f"{r['text']} at {datetime.fromtimestamp(r['due']):%I:%M %p, %d %b}" for r in pend)
            task, due = parse_reminder(raw)
            if task:
                self.memory.add_reminder(task, due.timestamp())
                return f"Done boss, I'll remind you: {task} at {due:%I:%M %p}."
            return "Tell me like: 'remind me to call mom in 10 minutes', boss."

        # --- notes ---
        m = re.search(r"^(?:note|yaad rakho|remember)[:\s]+(.+)", ql)
        if m or has("take a note", "write a note"):
            note = (m.group(1) if m else re.sub(r".*(?:note|yaad rakho)\s*", "", ql)).strip()
            self.memory.add_note(note); return f"Noted, boss: {note}"
        if has("read my notes", "show notes", "mere notes", "my notes"):
            notes = self.memory.recent_notes()
            return ("Your last notes, boss: " + " | ".join(notes)) if notes else "No notes yet, boss. Say 'note: ...' to add one."
        if has("clear notes", "delete notes"):
            self.memory.clear_notes(); return "All notes cleared, boss."

        # --- routines ---
        for name in self.cfg.routines:
            if name in ql:
                out = []
                for step in self.cfg.routines[name]:
                    out.append(self.handle(step))
                return f"Running '{name}', boss. " + " ".join(out)

        # --- small talk / help / fun (before play/search hijacks) ---
        if has("joke", "mazak"): return offline_brain(ql) or "Why did Spider-Man go to school? To improve his web-site!"
        if has("motivate", "motivation", "inspire", "motivation do"): return offline_brain(ql)
        if has("how are you", "kaise ho"): return offline_brain(ql)
        if has("what can you do", "commands", "tum kya kar sakte", "help", "madad"):
            name = self.memory.get_pref("user_name")
            return HELP + (f" (And hi {name}!)" if name else "")
        if re.match(r"^(hi|hello|hey|namaste|hii+)\b", ql):
            name = self.memory.get_pref("user_name")
            return f"Hey{' ' + name if name else ''} boss! SPRITE v2 here, ready to swing. What shall we do?"

        # --- time / date ---
        if has("what time", "the time", "time kya", "kitne baje"): return f"The time is {datetime.now():%I:%M %p}, boss."
        if has("what date", "date today", "aaj ki date", "what day", "aaj kaun sa din"):
            now = datetime.now(); return f"Today is {now:%A}, {now:%d %B %Y}, boss."

        # --- system info ---
        if has("battery", "battery kitni"): return actions.battery_info()
        if has("wifi", "wi-fi", "internet connected", "which network"): return actions.wifi_info()
        if has("cpu", "ram report", "system performance", "system stats", "laptop health"): return actions.system_stats()
        if has("system info", "about this laptop", "your system"): return actions.system_stats()

        # --- clipboard ---
        m = re.search(r"(?:copy|clipboard par dalo|clipboard pe rakho)\s+(.+?)\s+(?:to clipboard|clipboard mein|clipboard par)$", ql)
        if m: return actions.clipboard_set(m.group(1).strip())
        if has("read clipboard", "what is in clipboard", "whats in my clipboard", "clipboard kya hai", "show clipboard"):
            return "Clipboard: " + actions.clipboard_get()

        # --- files ---
        m = re.search(r"(?:find|dhundo|where is|kahan hai)\s+(?:my\s+)?(.+?)(?:\s+file)?$", ql)
        if m and has("find", "dhundo", "where is", "kahan hai"):
            self.last_find = m.group(1).strip()
            return actions.find_file(self.last_find)

        # --- volume / brightness ---
        m = re.search(r"set volume to\s*(\d+)", ql)
        if m: return actions.set_volume(absolute=int(m.group(1)))
        if has("volume up", "increase volume", "louder", "awaz badhao"): return actions.set_volume(level=+15)
        if has("volume down", "decrease volume", "quieter", "lower volume"): return actions.set_volume(level=-15)
        if has("mute", "unmute"): return actions.set_volume(level=0)
        m = re.search(r"(?:brightness|screen ki roshni).*?(\d+)", ql)
        if m: return actions.set_brightness(int(m.group(1)))
        if has("brightness up", "brightness badhao", "brighter"): return actions.set_brightness(85)
        if has("brightness down", "brightness kam karo", "darker", "dim"): return actions.set_brightness(35)

        # --- screenshot ---
        if has("screenshot", "screen shot"): return actions.screenshot()

        # --- lock & power ---
        if has("lock") and has("laptop", "pc", "computer", "screen", "lock"): return actions.lock_pc()
        if has("shutdown", "shut down", "restart", "reboot", "sleep"):
            action = "restart" if has("restart", "reboot") else "sleep" if has("sleep") else "shutdown"
            if "confirm" in ql or not self.cfg.confirm_destructive:
                return actions.power(action)
            self.pending = (action, lambda a=action: actions.power(a))
            return f"⚠️ Boss, '{action}' will {action} this laptop. Say 'yes' to confirm, or 'no' to cancel."

        # --- close app ---
        m = re.search(r"close (.+)", ql)
        if m: return actions.close_app(m.group(1).strip())

        # --- plugins (weather, dice, ...) ---
        for pat, fn in self.plugin_commands:
            mm = pat.search(ql)
            if mm:
                try: return fn(self, mm, ql)
                except Exception as e: log.warning("plugin handler failed: %s", e); break

        # --- play ---
        m = re.search(r"(?:play|search youtube for|youtube search for)\s+(.+)", ql)
        if m: return self._play(m.group(1).strip())

        # --- search ---
        m = re.search(r"(?:search for|search|google|dhundo|look up)\s+(.+)", ql)
        if m:
            query = m.group(1).strip().removeprefix("for ").strip()
            self.last_search = query
            webbrowser.open(f"https://www.google.com/search?q={quote_plus(query)}")
            return f"Searching Google for '{query}', boss."

        # --- open app / site / file (incl. Hinglish suffix: 'youtube kholo' -> 'youtube open') ---
        m_suffix = re.match(r"^(.+?)\s+(?:open|khol|kholo)$", ql)
        if m_suffix and "todays" not in ql:
            target = m_suffix.group(1).strip()
            if target.endswith((".pdf", ".docx", ".txt", ".mp4", ".png", ".jpg")):
                self.last_find = target; return actions.open_first_found(target)
            return actions.open_target(target, self.cfg)
        m = re.search(r"(?:open|launch|start|go to|visit|khol|kholo)\s+(.+)", ql)
        if m:
            target = re.sub(r"\s+(please|now|for me|karo|kar do)$", "", m.group(1).strip())
            if target.endswith((".pdf", ".docx", ".txt", ".mp4", ".png", ".jpg")):
                self.last_find = target; return actions.open_first_found(target)
            return actions.open_target(target, self.cfg)
        if ql in self.cfg.apps: return actions.open_target(ql, self.cfg)
        app_key = fuzzy_app(ql, self.cfg.apps)
        if app_key and len(ql.split()) == 1 and app_key != ql:
            return actions.open_target(app_key, self.cfg)

        # --- chat: local LLM (with memory context) -> offline brain ---
        msgs = self.memory.history(6)[:-1]  # last entry is current user msg (already logged)
        text, provider = ask_llm(self.cfg, msgs + [{"role": "user", "content": raw}])
        if text: return text
        ob = offline_brain(raw)
        if ob: return ob
        return ("Hmm boss, my offline brain is small. Install Ollama ('ollama pull llama3.2') for full smart chat — "
                "or try a command: 'open YouTube', 'remind me in 10 minutes to exercise', 'calculate 99 * 3'.")

    def _play(self, query: str) -> str:
        self.last_play = query
        if query in ("music", "a song", "song", "lofi", "lo-fi", "lofi music", "lo-fi music") or "lofi" in query:
            webbrowser.open("https://www.youtube.com/results?search_query=lofi+beats+to+relax+study")
            return "Playing lo-fi beats for you on YouTube, boss. Chill mode on."
        webbrowser.open(f"https://www.youtube.com/results?search_query={quote_plus(query)}")
        return f"Playing '{query}' on YouTube, boss."
