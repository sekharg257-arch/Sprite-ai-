# sprite-rs — Native Rust Core for SpriteAssistant

Clean-room Apache-2.0 multi-crate Rust workspace synthesized from the strongest architectural patterns across our cloned reference repositories (`OpenJarvis/rust`, `OpenUltron`, `DeskDive`, `freefall`, `obscura`, `mem0`, `Ultron`, and `saasagelabs/twring`), while keeping the existing Python + React HUD completely intact.

## Workspace Layout

- `crates/sprite-core` — shared config, `EventBus`, `OrbState`, `TypedRegistry`, RTX 3050 + RAM telemetry (`sysinfo` + read-only `nvidia-smi`).
- `crates/sprite-security` — secret redaction, prompt-injection scanner, taint escalation, SSRF guard, SHA-256 `ApprovalToken` HITL binding, double-Esc `KillSwitch` & `InputArbiter`.
- `crates/sprite-memory` — 3-tier memory (`L1` RAM ring buffer, `L2` SQLite FTS5 facts in `data/sprite_rs_memory.db`, `L3` audit log & `11_skills_registry/` `SKILL.md` indexer).
- `crates/sprite-models` — native Windows DPAPI `.dpapi` vault reader (`zeroize`) + async HTTP `429` cooldown failover router (Ollama GPU 0, Gemini, Groq, OpenRouter, NVIDIA NIM, Cloudflare Workers AI, OpenAI, Tavily, Brave).
- `crates/sprite-tools` — argv-only Windows app/URI launcher (zero `shell=True`, zero `cmd /c`), 67-repo vendor scanner, reversible file organizer w/ JSON undo log, `contacts.json` lookup.
- `crates/sprite-ring` — clean-room SpriteRing port (<=140-char sanitized spoken alerts, 6/hr cap, DND, 40-word vocabulary, `twring_requests.md`, approval escalation timers).
- `crates/sprite-cli` — `sprite-rs.exe` CLI (`clap`), loopback-only Axum 0.7 HTTP/WS server + `ServeDir` HUD host, and pure-Rust stdio JSON-RPC 2.0 MCP server.

## Hardware & Security Invariants

- **RTX 3050 6GB VRAM:** dedicated to Ollama (`main_gpu: 0`); `sprite-rs` allocates 0 MB VRAM.
- **Verified footprint:** `6.38 MB` (`6,688,256` bytes) release executable (`sprite-rs.exe`), `~10.96 MB` RAM, `0 MB` VRAM.
- **Loopback only:** binds strictly to `127.0.0.1`.
- **Zero `shell=True` / `cmd /c`:** every subprocess uses explicit argv lists.
- **No unsigned hot-loading:** `allow_hot_load_unsigned_code` is hardcoded to `false`.
- **Separate DB:** uses `data/sprite_rs_memory.db` so Python's `data/sprite_memory.db` is untouched.
- **License isolation:** zero AGPL server code copied (`openviking`, `openedai-speech`, `twring` gateway/relay); `agentmemory` (`Elastic-2.0`) isolated.

## Build & Verify

```powershell
Set-Location C:\SpriteAssistant\sprite_rs
cargo check --workspace
cargo test --workspace
cargo clippy --workspace --all-targets
cargo build --release
```

## Common Commands

```powershell
.\target\release\sprite-rs.exe doctor
.\target\release\sprite-rs.exe telemetry
.\target\release\sprite-rs.exe repos
.\target\release\sprite-rs.exe skills
.\target\release\sprite-rs.exe open whatsapp
.\target\release\sprite-rs.exe ask "Status summary"
.\target\release\sprite-rs.exe serve --port 8081
.\target\release\sprite-rs.exe supervise --port 8000 --once
.\target\release\sprite-rs.exe supervise --port 8000
.\target\release\sprite-rs.exe mcp
```

## Parity With Python Sidecars

| Capability | Status |
|---|---|
| Config, EventBus, telemetry, 67-repo scan, 80-skill index | **Native Rust (`sprite-rs`)** |
| DPAPI vault read + zeroize + HTTP 429 multi-key router | **Native Rust (`sprite-rs`)** |
| 3-tier SQLite FTS5 memory, audit log, KillSwitch, SHA-256 approvals | **Native Rust (`sprite-rs`)** |
| App/URI launcher, reversible file organizer, `contacts.json` | **Native Rust (`sprite-rs`)** |
| SpriteRing (`twring` clean-room), Axum HUD server, stdio MCP | **Native Rust (`sprite-rs`)** |
| Live OpenCV `cv2.imshow` webcam gestures, `faster-whisper`/`openwakeword`, `python-docx`/`reportlab`, Gemini Live WebRTC audio | Delegated to existing Python stack |
