# SpriteAssistant Threat Model

## Core Security Invariants
1. **No In-Process Hot-Loading of LLM-Generated Code**: `08_sandbox_and_exec/skill_forge/` replaces Ultron's unsafe AST-check + `exec` hot-loader. Generated skills must pass static import denylist, isolated subprocess/WSL2/container tests (`--network none` when Docker/bwrap available), SHA-256 signing, and explicit Tier-3 HITL approval before entering `11_skills_registry/custom_signed/`.
2. **Tiered HITL Confirmation Gate (`sprite_core.policy`)**:
   - **Tier 0 (`READ_ONLY`)**: Auto-allowed (search, observe, read workspace).
   - **Tier 1 (`SCOPED_WRITE`)**: Allowed inside workspace sandbox with audit log entry.
   - **Tier 2 (`MUTATION`)**: Explicit approval token bound to `proposal_id` + `args_sha256` + 30s TTL.
   - **Tier 3 (`DESTRUCTIVE`)**: Explicit approval token + voiceprint verification when approved by voice (UI button click required if `voiceprint_verified=False`).
3. **Indirect Prompt-Injection Escalation**: Content from web DOM (`untrusted_web`), OCR/screen (`untrusted_screen`), and RAG documents (`untrusted_doc`) is tagged with `source_trust` and automatically escalates `SCOPED_WRITE` proposals to `MUTATION` (Tier 2).
4. **Secret Redaction & Zero Credential Injection**: Regex scrubber strips `sk-*`, `nvapi-*`, `ghp_*`, and `Bearer *` tokens from audit logs, HUD event streams, and outbound model calls. Zero raw credentials are passed into sandboxed workers or target VMs.
5. **Loopback-Only Control Plane**: FastAPI core binds strictly to `127.0.0.1:8000` with session token auth on mutating routes (`/api/v1/approve`, `/api/v1/kill`, `/api/v1/chat`).
6. **Physical Kill-Switch**: `DesktopPort.session_stop()` mirrors DeskDive's `Esc ×2` + physical mouse takeover deadband (`< 200 ms` abort target).
7. **Default-Deny Channel Pairing**: `sprite_gateways` adapters refuse unauthorized Telegram/Discord/WS senders unless explicitly allowlisted.
8. **Zero `shell=True`**: All subprocesses use argv arrays only (`asyncio.create_subprocess_exec` / `subprocess.run(..., shell=False)`).
