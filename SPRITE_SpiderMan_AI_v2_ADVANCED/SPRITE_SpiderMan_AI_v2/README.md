# 🕷️ SPRITE v2.0 — Advanced Spider-Man Local AI

**Smart Personal Robotic Intelligence Task Executor • Spider Protocol**
Your JARVIS-style AI that lives on *your* laptop. Local-first, no account, no subscription.

> With great power comes great responsibility, boss — v2 uses it wisely. 🕷️

---

## 🚀 Quick Start (Windows, 3 minutes)

1. Install **Python 3.11+** from <https://www.python.org/downloads/> — tick **“Add python.exe to PATH”**.
2. Unzip `SPRITE_SpiderMan_AI_v2` anywhere (Desktop fine).
3. Double-click **`INSTALL.bat`** → creates an isolated `.venv`, installs voice/system libraries, runs a health check.
4. Double-click **`START_SPRITE.bat`** → Spider-HUD v2 opens (animated reactor orb, live CPU/RAM/battery status).
5. Click **🎤 MIC**, say **“Hey Sprite, YouTube kholo”** — Hinglish works! 🎉

No mic? `START_TEXT_MODE.bat` gives full terminal chat. macOS/Linux: `python3 -m pip install -r requirements.txt && python3 sprite_ai.py`

---

## 🗣️ Everything SPRITE v2 Can Do

| Category | Say this |
|---|---|
| **Apps & web** | `open YouTube` · `YouTube kholo` · `open notepad` · fuzzy names work (`youtub` → YouTube) |
| **Music** | `play lofi music` · `play Arijit Singh songs` · `phir se chalao` (replay) |
| **Search** | `search for cricket news` · `dhundo best laptop` |
| **Weather** *(plugin)* | `weather in Delhi` · `Mumbai ka mausam` |
| **Reminders** | `remind me to call mom in 10 minutes` · `remind me to study at 7:30 pm` · `reminders list` |
| **Notes & memory** | `note: buy milk` · `read my notes` · `my name is Aarav` (SPRITE remembers you forever) |
| **Maths** | `calculate 128 * 46 + 7` · `10 km in miles` · `100 celsius in fahrenheit` (safe evaluator — no code injection) |
| **System** | `battery` · `wifi status` · `cpu ram report` · `volume up` / `set volume to 40` · `brightness up/down/to 60` |
| **Capture** | `take a screenshot` (saved in SPRITE folder) |
| **Clipboard** | `copy hello world to clipboard` · `read clipboard` |
| **Files** | `find my resume file` → `open it` (searches Downloads/Documents/Desktop) |
| **Routines** | `morning routine` · `movie mode` · `study mode` · `night mode` (customisable in config.json) |
| **Fun** | `tell me a joke` · `flip a coin` · `roll a dice` · `motivate me` |
| **Chat** | Ask anything — local LLM if installed, smart offline brain otherwise |
| **Power** | `lock my laptop` · `shutdown` → SPRITE asks **“say yes”** before doing it 🔒 |

---

## 🧠 Give SPRITE a Full Local Brain (Optional, Recommended)

SPRITE v2 supports **any** local model server — pick one:

- **Ollama** (easiest): install from <https://ollama.com>, then `ollama pull llama3.2` — done.
- **LM Studio / GPT4All / llama.cpp**: start their local server, set `"llm_base_url"` in `config.json` (default LM Studio `http://localhost:1234/v1`).
- **“auto” mode** (default): SPRITE probes Ollama → local server → offline brain with fast timeouts, so chat **never hangs** and always answers.

Fully offline voice-to-text too: `pip install faster-whisper`, set `"stt_provider": "whisper"` in config.

## 🛠️ Architecture (Senior-Dev Tour)

```
sprite_ai.py              thin entry point: wiring only (--cli/--voice-only/--doctor/--selftest)
sprite_pkg/
  config.py               typed config: defaults → config.json → SPRITE_* env overrides, validated
  memory.py               SQLite memory: notes, history, prefs, reminders (thread-safe)
  nlu.py                  wake-word strip, Hinglish synonyms, fuzzy app match, reminder parsing
  brain.py                orchestrator: context, confirmations, intent dispatch, LLM fallback chain
  actions.py              system actions (shell=False-first, lazy imports, human errors)
  calculator.py           AST-whitelist maths + unit conversion (never eval())
  llm.py                  provider abstraction: Ollama | OpenAI-compat | offline brain
  voice.py                TTS (pyttsx3) + STT (Google / faster-whisper), state callbacks for the orb
  scheduler.py            background reminder thread
  plugins.py + plugins/   drop-in plugins — see weather_jokes.py (weather/dice/coin)
  doctor.py               --doctor health check with fix hints
  gui.py                  animated Spider-HUD: reactor orb states, live stats, chat, quick grid
tests/test_sprite.py      15 unittest cases (stdlib only):  py -m unittest discover -s tests -v
```

**Design principles:** local-first privacy (notes/history in a local SQLite DB, secrets only via env vars) ·
graceful degradation (missing mic/library never crashes SPRITE) · destructive actions need confirmation ·
every failure returns a human sentence, not a traceback.

## 🔌 Write Your Own Plugin (2 minutes)

Create `plugins/my_plugin.py`:
```python
import re
def _hello(brain, m, text): return "Hello from my plugin, boss!"
COMMANDS = [(re.compile(r"say hello from plugin"), _hello)]
```
Restart SPRITE — your command is live. Bad plugins are skipped safely.

## 🔧 Developer Commands

```bat
python sprite_ai.py --doctor     :: health check (mic, libs, Ollama, plugins)
python sprite_ai.py --selftest   :: safe smoke test, opens nothing
python sprite_ai.py --cli        :: text mode
python sprite_ai.py --voice-only :: headless voice loop
python -m unittest discover -s tests -v
```

## ❓ Troubleshooting

| Symptom | Fix |
|---|---|
| “Python not found” | Reinstall Python with “Add to PATH” ticked |
| Mic hears nothing | Allow mic permission (Windows Settings → Privacy → Microphone) for Python |
| Volume does nothing | Re-run `INSTALL.bat` (installs Windows audio lib in `.venv`) |
| Chat is “offline brain” only | Install Ollama + `ollama pull llama3.2`, keep it running |
| PyAudio install error | Retry `INSTALL.bat`; or `py -m pip install pipwin && pipwin install pyaudio` inside `.venv` |
| Reminder didn't fire | SPRITE must be running — reminders fire while HUD/CLI is open |

## 🔒 Privacy & Safety
Notes, history, your name and reminders live in `sprite_memory.db` **on your laptop only**.
API keys (if ever used) go in the `SPRITE_LLM_API_KEY` environment variable — never in config files.
Shutdown/restart/sleep always require a spoken/type “yes” confirmation first.

---
*SPRITE v2.0.0 — Spider Protocol. “Hey Sprite, YouTube kholo!”* 🕷️
