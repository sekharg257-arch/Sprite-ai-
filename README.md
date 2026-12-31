# SpriteAssistant (S.P.R.I.T.E.)

Unified, local-first personal AI assistant with a FastAPI/asyncio core, Spider-Protocol React + Three.js Orb HUD, 3-tier SQLite FTS5 memory, DPAPI-encrypted secret vault, progressive-disclosure skills, bounded self-healing, and a native Rust sidecar/core (`sprite-rs`).

## Architecture

```mermaid
flowchart LR
    HUD["10_ui_hud (React 19 + Vite + Three.js)"] <-->|"127.0.0.1:8000 HTTP/WS"| Core["01_core/sprite_core (FastAPI Spine)"]
    Core --> Models["02_models (Ollama GPU 0 + OpenAI-compat)"]
    Core --> Mem["05_memory_and_context (L1/L2 FTS5 + L3)"]
    Core --> Skills["11_skills_registry (87 SKILL.md)"]
    Core --> Repos["data/repo_fts_index.db (73 repos, 9,627 chunks)"]
    Core --> Voice["03_voice_and_audio + 04_vision_and_gesture"]
    Core --> Act["06_computer_use + 07_browser_engine + 08_sandbox_and_exec"]
    Core --> Heal["self_heal.py + self_dev.py + project_scaffolder.py"]
    RS["sprite_rs (Native Rust Core / Supervisor)"] -.->|"Supervise / Alternate serve"| Core
    RS --> RSDB["data/sprite_rs_memory.db"]
```

## Quick Start

- **Desktop hotkey:** Press `Ctrl+Alt+S` (when bound to a Windows shortcut for the launcher) to open the standalone HUD window.
- **Python Core + standalone HUD window:**
  ```cmd
  start_sprite_app.cmd
  ```
  Pins Ollama to RTX 3050 GPU 0 (`CUDA_VISIBLE_DEVICES=0`, `OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_KEEP_ALIVE=2m`), starts `sprite.exe serve --port 8000` if not already listening, and opens Edge in `--app` mode.
- **Native Rust Core + HUD window:**
  ```cmd
  start_sprite_rs.cmd
  ```
- **Rust single-pass supervisor check:**
  ```powershell
  .\sprite_rs\target\release\sprite-rs.exe supervise --port 8000 --once
  ```
  To run the foreground supervisor loop, omit `--once`.

## Reference Index & Progressive Skills

- **Cloned reference corpus:** `79` shallow reference repositories under `13_vendor_reference/` (gitignored, read-only, tracked in `00_docs_and_specs/REPO_LOCK.yaml`).
- **Offline FTS5 search index:** `9,627+` indexed chunks in `data/repo_fts_index.db` (`chunks` and `chunks_fts` tables).
- **Skills registry:** `93` `SKILL.md` definitions under `11_skills_registry/`. Tier-0 index budget stays `<= 2,000` tokens; active skills per turn are capped at `<= 8` in `data/brain_settings.json` (`routing_mode: "offline"` default).

## Agent OS v2 & WinAI-OS

- **SpriteAssistant Agent OS v2 (`fa08e18`):** frosted-glass full-screen 3D HUD (`GlassFrame.tsx`, concentric-ring `OrbCanvas.tsx`, `Full-Screen (F11)` toggle, `fullscreen` launcher arg), single-owner voice `"stop"` barge-in + `AbortController`, recursive `args` + catastrophic Windows wipe safety locks, UIA chat-header guard in `whatsapp_desktop.py`, append-only temporal `decisions`/`episodes` FTS5 memory, optional DPAPI-stored Cloudflare Workers AI (`429` cooldown failover in Python and Rust), vault-excluding SQLite backup, SQLite WAL `concurrency = 1` job queue, and 7 least-privilege bots (`planner`, `coder`, `research`, `comms`, `memory`, `guard`, `creator`).
- **WinAI-OS (`win-ai-os/`, `a2d2520`):** standalone Milestones 0–6 zero-trust monorepo (`docs/ARCHITECTURE.md`, `docs/UPGRADES.md`, `docs/SECURITY_MODEL.md`, `docs/RUNBOOK.md`; Dual-LLM IFC taint lattice, Ed25519 leases, O(1) `kill_epoch`, CoW transactional 5-tier control stack, bi-temporal KG + RRF RAG, isolated Skill Forge with 3 sample skills, CSP-safe mobile PWA, owner-locked Telegram bot, full-duplex voice pipeline, `41/41` red-team `0.0%` bypass, `32/32` benchmark `100%`).

## Self-Heal Tiers

`01_core/sprite_core/self_heal.py` implements bounded two-tier recovery guarded by circuit breakers (`max_attempts_per_hour`, `cooldown_s`):

- **Tier-A (silent runtime recovery, on by default):** Ollama GPU-0 restart, DB directory / FTS index recovery, and camera lock reset without mutating source files.
- **Tier-B (grounded code patch healing):** searches across the 73-repo FTS5 corpus (plus optional vision diagnostics), creates backups before editing, validates with `ruff`/`mypy`/`py_compile` (and frontend checks when relevant), and auto-rolls back on any check failure.

## Security Invariants

- **Loopback only:** services bind strictly to `127.0.0.1` (`config.toml`: `bind_host = "127.0.0.1"`).
- **HITL approval gates:** Risk Tiers 0–3 (`01_core/sprite_core/policy.py`) require `ApprovalToken` bound by `args_sha256` and TTL (`30s` default); Tier-3 voice approvals require voiceprint verification. Indirect untrusted inputs escalate risk tier automatically.
- **DPAPI secret storage:** credentials are stored encrypted via Windows DPAPI and zeroized on read in `sprite-rs`; `redact_secrets` scrubs `sk-*`, `nvapi-*`, `ghp_*`, and `Bearer` tokens before logging or outbound calls.
- **Zero shell wrappers:** subprocess execution uses explicit argv lists only (no shell command string interpolation or `cmd /c` wrappers).
- **Protected security files:** `policy.py`, `vault.py`, `self_dev.py`, `self_heal.py`, `08_sandbox_and_exec/skill_forge/pipeline.py`, and `pyproject.toml` are blocked from automated self-editing.
- **No unsigned hot-loading:** `allow_hot_load_unsigned_code = false`.
- **License isolation:** AGPL reference server code is isolated and not copied into the Apache-2.0 core.

## Parity Table

| Capability | Python Stack | Native Rust (`sprite-rs`) |
|---|---|---|
| Loopback HTTP/WS server + HUD hosting | FastAPI + Uvicorn (`:8000`) | Axum 0.7 + `ServeDir` |
| Config, telemetry, health & supervisor | `sprite_core` | `sprite-core` / `sprite-cli` (`supervise --once`) |
| 3-tier memory + SQLite FTS5 | `data/sprite_memory.db` | `data/sprite_rs_memory.db` |
| DPAPI vault + secret redaction + multi-key router | `vault.py` + `openai_compat_adapter.py` | `sprite-models` (`zeroize` + 429 cooldown) |
| Repo scan & skill indexing | `repo_index.py`, `sprite_skills` | `sprite-tools` (repo scan), `sprite-memory` (skill index) |
| Starter project scaffolding (`C:\SpriteProjects`) | `project_scaffolder.py` | Delegated to Python stack |
| SpriteRing alerts + stdio MCP | `twring_bridge.py`, `mcp_bus.py` | `sprite-ring`, `sprite-cli mcp` |
| OpenCV webcam gestures, Whisper/wakeword, vision eyes, Live audio | **Primary** | Delegated to Python stack |

## Verification Commands

### Python
```powershell
C:\SpriteAssistant\.venv\Scripts\ruff.exe check 01_core 02_models 05_memory_and_context 11_skills_registry 14_evals_and_tests
C:\SpriteAssistant\.venv\Scripts\mypy.exe 01_core/sprite_core 02_models/sprite_models
C:\SpriteAssistant\.venv\Scripts\pytest.exe -q
```
Coverage threshold in `pyproject.toml`: `--cov-fail-under=80`.

### Frontend (`10_ui_hud`)
```powershell
Set-Location C:\SpriteAssistant\10_ui_hud
npm run typecheck
npx vitest run
npm run build
```

### Rust (`sprite_rs`)
```powershell
Set-Location C:\SpriteAssistant\sprite_rs
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
cargo build --release
.\target\release\sprite-rs.exe supervise --port 8000 --once
.\target\release\sprite-rs.exe doctor
```

Measured release binary size: `sprite-rs.exe` is `6,688,256` bytes (~`6.38` MiB) and allocates `0` MB GPU VRAM (VRAM stays reserved for Ollama on GPU 0).
