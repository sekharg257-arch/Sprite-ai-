# SpriteAssistant — Unified Architecture Specification

## Design Principles
1. **Single Spine**: One FastAPI + asyncio orchestrator (`01_core/sprite_core`) with typed port interfaces (`ModelPort`, `MemoryPort`, `DesktopPort`, `BrowserPort`, `ExecPort`, `VoicePort`, `ChannelPort`). Zero duplicate in-process agent loops.
2. **Valid Python Packages Inside Numbered Directories**: Numbered root folders keep navigation clean while importable Python packages live in valid named subpackages (`sprite_core`, `sprite_models`, `sprite_memory`, `sprite_skills`, `sprite_desktop`, `sprite_browser`, `sprite_exec`, `sprite_voice`, `sprite_vision`, `sprite_gateways`).
3. **Hardware-Gated Profiles**: Default `tier_1_hybrid` (RTX 3050 6 GB GPU 0, 16 GB RAM): local Ollama 2B–7B + optional OpenRouter/NVIDIA NIM Nemotron 3 Nano fallback; PersonaPlex 7B isolated in opt-in WSL2/Docker profile so GPU never OOMs.
4. **Progressive Disclosure**: Tier-0 FTS5 skill index stays `<= 2,000` tokens; active loaded `SKILL.md` capped at `<= 5` skills / `<= 6,000` tokens per turn.
5. **Defense-in-Depth**: HITL tiers 0–3 (`args_sha256` + TTL + voiceprint gate), indirect prompt-injection risk escalation, secret redaction, physical kill-switch, and quarantined `skill_forge`.

## Layer Map
- `00_docs_and_specs/` — Architecture, threat model, license manifest, repo lockfile, legacy inventory
- `01_core/sprite_core/` — Config, immutable models, HITL policy, typed registry, MCP bus, event bus, router, FastAPI server
- `02_models/sprite_models/` + `profiles/` — Ollama & OpenAI-compatible adapters + `tier_1_hybrid`..`tier_4_80gb` YAML profiles
- `03_voice_and_audio/sprite_voice/` + `sidecars/personaplex_wsl/` — Mic/VAD/STT/TTS pipeline, speaker ID, optional DSP filter, WSL2 PersonaPlex sidecar
- `04_vision_and_gesture/sprite_vision/` — Frame-diff capture gate, ROI cropper, `opencv-python-headless` gesture detector, OCR tagging
- `05_memory_and_context/sprite_memory/` + `sidecars/` — `MemoryPort`, L1 session buffer, L2 SQLite/FTS5 facts + audit log + KG, L3 vector store, Friday-style doc RAG, disabled-by-default `agentmemory_mcp` & `openviking_agpl` sidecars
- `06_computer_use/sprite_desktop/` — `DesktopPort`, DeskDive stdio MCP client + physical kill-switch, OpenUltron GUI Pilot & freefall adapters
- `07_browser_engine/sprite_browser/` — `obscura` CDP runner + `browser-use` agent adapter (`untrusted_web` tagged)
- `08_sandbox_and_exec/sprite_exec/` + `skill_forge/` — Apache-2.0 Rust OpenInterpreter WSL2/Docker worker, NOCA/OpenShell override, quarantined 4-stage `skill_forge`
- `09_channels_and_gateways/sprite_gateways/` — `BasePlatformAdapter`, default-deny pairing allowlist, CLI, WebSocket, Telegram, Discord, Android bridge
- `10_ui_hud/` — Unified React 19 + TypeScript + Vite + Tailwind v4 + Three.js 60 FPS Orb HUD + HITL modal + kill-switch bar + audit/skill/memory inspector
- `11_skills_registry/sprite_skills/` — SQLite FTS5 Tier-0 indexer + progressive-disclosure loader + unsigned-skill refusal in `custom_signed/`
- `12_legacy_projects/` — Optional destination for archived legacy prototypes (see `LEGACY_INVENTORY.md`)
- `13_vendor_reference/` — Gitignored `--depth 1` shallow reference clones (read-only, pinned in `REPO_LOCK.yaml`)
- `14_evals_and_tests/` — Unit, integration, security red-team, and benchmark suites (`>= 80%` coverage gate)
- `15_ops_and_scripts/` — `bootstrap.ps1`, `docker-compose.yml`, `license_audit.py`
