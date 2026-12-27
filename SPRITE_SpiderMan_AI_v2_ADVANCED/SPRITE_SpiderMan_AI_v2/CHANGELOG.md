# Changelog — SPRITE (Spider Protocol)

## v2.0.0 — Advanced (this release)
- **Architecture:** modular `sprite_pkg/` (config, memory, nlu, brain, actions, calculator, llm, voice, scheduler, plugins, doctor, gui) with a thin entry point; `pyproject.toml`.
- **Memory:** persistent SQLite store — notes, conversation history, user preferences (remembers your name), reminders.
- **NLU:** Hinglish synonyms (`YouTube kholo`, `awaz badhao`, `yaad dilao`), fuzzy app matching for misheard names, suffix-verb commands.
- **Reminders:** natural parsing (`in 10 minutes`, `at 7:30 pm`, `tomorrow`), background scheduler that speaks reminders.
- **Maths:** safe AST calculator + unit/temperature conversion (no `eval()`).
- **System:** brightness control, Wi-Fi status, CPU/RAM report, set-volume-to-N, clipboard read/write, file finder, spoken follow-ups (“play it again”, “open it”).
- **Routines:** morning/movie/study/night modes, customisable in config.
- **LLM:** provider chain Ollama → any OpenAI-compatible local server (LM Studio…) → offline brain, with fast availability probes; API keys via env only.
- **Voice:** pluggable STT (Google or fully-local faster-whisper), TTS state callbacks.
- **GUI:** animated reactor orb (idle/listening/speaking), live CPU/RAM/battery status bar, quick-command grid.
- **Plugins:** auto-discovered `plugins/*.py` (weather via wttr.in, dice, coin included).
- **Ops:** `--doctor` health check, `--selftest`, rotating logs, `.venv`-based installer, 15 unit tests.
- **Safety:** destructive actions require yes/no confirmation; context-aware pending actions.

## v1.0.0
- First Spider-Man themed JARVIS-style assistant: wake word, open/play/search, screenshot, volume, notes, lock, jokes, Tkinter HUD.
