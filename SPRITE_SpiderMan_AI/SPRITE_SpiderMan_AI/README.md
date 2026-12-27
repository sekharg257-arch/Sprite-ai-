# 🕷️ SPRITE — Your Spider-Man Themed Local AI

**SPRITE = Smart Personal Robotic Intelligence Task Executor**
*Spider Protocol • Your own JARVIS / Alexa / Siri-style AI, living on YOUR laptop.*

> With great power comes great responsibility… and now, with great AI comes great convenience, boss. 🕷️

SPRITE is **local-first**: clicks, apps, screenshots, volume, notes and commands all run on your
laptop. Chat works offline too (built-in brain). Add the free **Ollama** local model (optional, step 4)
and SPRITE gets a full smart brain — still 100% on your machine, no cloud, no account, no subscription.

![theme](sprite_theme.txt)

---

## 🚀 Quick Start (Windows — 3 minutes)

1. **Install Python** (once only): download from <https://www.python.org/downloads/>
   → tick **“Add python.exe to PATH”** → Install.
2. **Unzip** this `SPRITE_SpiderMan_AI` folder anywhere (Desktop is fine).
3. Double-click **`INSTALL.bat`** — it installs the voice libraries for you.
4. Double-click **`START_SPRITE.bat`** — the Spider-HUD opens. SPRITE says hello!
5. Click **🎤 MIC** and say:
   > **“Hey Sprite, open YouTube”**
   
   …or just type commands in the box. No mic? Use `START_TEXT_MODE.bat`.

> **macOS/Linux:** `python3 -m pip install -r requirements.txt` then `python3 sprite_ai.py`

---

## 🗣️ What SPRITE Can Do

Say **“Hey Sprite …”** (or just type it):

| Say this | SPRITE does |
|---|---|
| `open YouTube` / `open Gmail` / `open WhatsApp` | Opens the site/app |
| `open notepad`, `open calculator`, `open paint`, `open Chrome`, `open VS Code` | Launches the app |
| `play lofi music` / `play <song name>` | Plays it on YouTube |
| `search for cricket news` | Google search in your browser |
| `take a screenshot` | Saves a PNG in the SPRITE folder |
| `volume up` / `volume down` / `mute` | Controls your Windows volume 🔊 |
| `note: buy milk tomorrow` | Remembers it in `sprite_notes.txt` |
| `read my notes` | Reads your last notes back |
| `what is the time` / `what date is today` | Time & date |
| `battery status` | Battery % + time left |
| `lock my laptop` | Locks Windows instantly 🔒 |
| `close notepad` | Closes that app |
| `tell me a joke` / `motivate me` | Spider-puns & hero motivation 😄 |
| `what can you do` | Full powers list |
| `shutdown confirm` / `restart confirm` | Power off/restart (**needs the word “confirm”** — safety!) |
| anything else (chat/questions) | Built-in brain, or your local Ollama AI if installed |

Quick buttons under the chat do the same in one click. Add your own shortcuts in **`config.json` → `apps`** —
e.g. `"my college": "https://your-college-site.com"`, then say *“Hey Sprite, open my college”*.

---

## 🧠 Step 4 (Optional but Recommended): Give SPRITE a Real Local Brain

1. Install **Ollama** from <https://ollama.com> (free, runs AI models on your laptop).
2. Open Command Prompt and run:
   ```
   ollama pull llama3.2
   ```
3. Restart SPRITE. Now chat questions (“explain photosynthesis”, “write a birthday message”…) get smart answers —
   **entirely offline after download.** No data leaves your laptop.

Small laptop? Try `ollama pull phi3:mini` instead and set `"ollama_model": "phi3:mini"` in `config.json`.

---

## 🎤 Voice Tips

- Click **MIC ON**, wait for “Listening…”, say **“Hey Sprite, open YouTube”** in one line.
- SPRITE also hears direct commands without the wake word (`open …`, `play …`, `volume …`).
- Voice-to-text uses Google's free speech service, so the mic feature needs internet.
  Everything else (typing, apps, offline brain, Ollama chat) works **without internet**.
- Noisy room? Get closer to the mic, or just type — SPRITE never judges. 😎

## 🕷️ Spider-Man Theme

- Red web HUD, blue suit panels, “Spider Protocol” boot greeting, hero-dark window.
- **Change SPRITE's voice:** edit `"voice_rate"` (speed) in `config.json`. On Windows you can add
  `"voice_id_contains": "david"` (or another installed voice name) for a different voice.
- **Rename your AI:** change `"assistant_name"` and add it to `"wake_words"` — e.g. call it “Webby”.

## 🔒 Safety Built In

- `shutdown` / `restart` / `sleep` **refuse** unless you add the word **confirm**.
- SPRITE only does what you say on **your** laptop — no cloud account, no spying, notes stay in a local `.txt`.

## 🛠️ Troubleshooting

| Problem | Fix |
|---|---|
| “Python not found” | Reinstall Python, tick “Add to PATH”, reopen the folder |
| Mic hears nothing | Allow mic permission for Python/Windows; check default mic in Sound settings |
| Volume command does nothing | Re-run `INSTALL.bat` (installs the Windows audio library) |
| App won't open | Use its exact name or add its path/URL in `config.json` → `apps` |
| Ollama answers missing | Run `ollama pull llama3.2`, keep Ollama open, then restart SPRITE |
| `PyAudio` install fails | Try `py -m pip install pipwin && pipwin install pyaudio` |

## 📁 Files

```
SPRITE_SpiderMan_AI/
├── sprite_ai.py          ← the brain + Spider-HUD + voice (single file)
├── config.json           ← name, wake words, your apps/websites, AI model
├── INSTALL.bat           ← Windows one-click installer
├── START_SPRITE.bat      ← ▶ launch SPRITE (GUI + voice)
├── START_TEXT_MODE.bat   ← launch without a mic
├── requirements.txt      ← voice/system libraries
└── sprite_notes.txt      ← created automatically (your remembered notes)
```

---
*SPRITE v1.0 — Spider Protocol. Made for your laptop, boss. Now swing — go tell it: “Hey Sprite, open YouTube!”* 🕷️
