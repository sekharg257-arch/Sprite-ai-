# Legacy Inventory & Triage (`c:\SpriteAssistant\`)

> **Policy**: Zero existing files deleted or moved destructively. Every pre-existing item discovered during Phase 0 is preserved in place and triaged below.

## Host Environment Verified (Phase 0)
- **OS**: Windows 11 (build 26300)
- **GPU**: NVIDIA GeForce RTX 3050 6GB Laptop GPU (`6144 MiB` total / `6001 MiB` free)
- **RAM**: `15.69 GB` total (`4.16 GB` free at scan time)
- **Disk (`C:`)**: `685.09 GB` free / `267.61 GB` used
- **Selected Hardware Profile**: **`tier_1_hybrid`** (local Ollama GPU 0 + optional OpenRouter/NVIDIA NIM cloud fallback; no concurrent PersonaPlex 7B + Nemotron 3 Nano)
- **Toolchains**: `uv`, `python 3.11`, `node v26.15.1`, `npm 11.21.3`, `git 2.56.1`, `ollama`, `wsl (Ubuntu)`. Absent: `docker`, `rustc`/`cargo` (native Rust release binaries optional with checksum verification).

## Pre-Existing Items (Preserved Intact)

| Item | Type | Size / Files | Disposition | Notes |
|---|---|---|---|---|
| `bootstrap_sprite.py` | File | `66,641 B` | **Archive / Reference** | Older standalone monolithic bootstrapper; superseded by `15_ops_and_scripts\bootstrap.ps1` + typed packages. |
| `Founder_Labs_Skydive_Guide.pdf` | File | `69,100 B` | **Keep (Reference)** | Reference PDF guide for Skydive-style desktop automation patterns. |
| `data/lists.md` | File | `36 B` | **Keep (User Data)** | Legacy user note list; never deleted or overwritten. |
| `OpenUltron/` | Dir | `79,968 files` (incl. `.venv`, `src/`, `frontend/`, `rust/`, `android/`) | **Keep In-Place / Adapt** | Active local clone of `codeWithNitish01/OpenUltron`. Referenced directly for HITL, voice ID, GUI Pilot, and Android bridge patterns. Kept untouched so its `.venv` stays intact. |
| `sprite-v2/` | Dir | `50 files` (`sprite/`, `tests/`, `sprite_app.py`) | **Adapt / Keep Reference** | Earlier thin front-end over OpenUltron/OpenJarvis. Patterns superseded by `01_core/sprite_core` + `06_computer_use/sprite_desktop`. |
| `SPRITE_SpiderMan_AI/` | Dir | `8 files` (`sprite_ai.py`, `sprite_theme.txt`) | **Archive / Reference** | Early Spider-Man theme prototype. |
| `SPRITE_SpiderMan_AI_v2_ADVANCED/` | Dir | `41 files` (`sprite_pkg/`, `plugins/`, `sprite_memory.db`) | **Archive / Reference** | Earlier v2 prototype; note local `sprite_memory.db` preserved untouched. |
| `syam_skydive/` | Dir | `8,302 files` (incl. `node_modules`, Electron app) | **Keep In-Place / Reference** | `Syam916/syam_skydive` Electron voice-desktop prototype (EN/HI/Hinglish); kept intact for UX reference. |

## Recommended Manual Cleanup (Optional, User-Approved Only)
Nothing is deleted automatically. Once Phase 0–6 verification completes, you may optionally move `bootstrap_sprite.py`, `sprite-v2/`, `SPRITE_SpiderMan_AI/`, and `SPRITE_SpiderMan_AI_v2_ADVANCED/` into `12_legacy_projects/` after reviewing them.
