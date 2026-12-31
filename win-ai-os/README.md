# WinAI-OS

Fail-closed, least-privilege local Windows 11 desktop agent operating system built around Session 0 / Session 1+ separation, Dual-LLM Information Flow Control (IFC), cryptographic capability leases, CPU-only perception, GPU-0 local System 1 inference, and transactional CoW rollback.

> **Current Stage:** **Milestone 0 — Audit, Upgrade & Scaffold**. Architecture, 12-point baseline audit, threat model, fail-closed YAML configs, CI, and typed empty package scaffold are complete and verified. Runtime modules land in subsequent milestones.

## Documentation

- [ARCHITECTURE.md](./docs/ARCHITECTURE.md) — System flowchart, Dual-LLM IFC/lease/rollback sequence diagram, Windows Session 0 vs 1+ boundary, Dell G15 5530 hardware budget, monorepo layout, and honest plugin notes.
- [UPGRADES.md](./docs/UPGRADES.md) — 12 baseline audit findings (IPC framing, Session 0 DPAPI, Secret Broker, DAG replay, taint lattice, leases/`kill_epoch`, skill drift, model routing, sandbox isolation, CoW rollback, Tier 0–5 & STA threading, bi-temporal memory & honest skill provenance).
- [SECURITY_MODEL.md](./docs/SECURITY_MODEL.md) — Threat actors, trust boundaries, taint matrix, `side_effect_class` rules, fail-closed invariants, `kill_epoch` semantics, and red-team acceptance gate (`0%` unauthorized privileged execution).

## Configuration (Fail-Closed Defaults)

- [`config/policy.yaml`](./config/policy.yaml) — Default-deny policy, taint lattice, capability leases, sandbox (`--network=none`), rollback, and skill drift rules.
- [`config/privacy_exclusions.yaml`](./config/privacy_exclusions.yaml) — Excludes password managers, banking/finance surfaces, private/incognito browsing, OS credential UIs, and secret files from capture.
- [`config/models.yaml`](./config/models.yaml) — Dell G15 5530 budget (`RTX 3050 6GB` = System 1 Ollama GPU-0 only; `16 GB RAM`; perception/VAD/OCR/embeddings CPU-only) and disabled-by-default `off_laptop: true` frontier routes (including Cloudflare Workers AI 10k Neurons/day free-tier cap).

## Target Hardware Profile

- **OS:** Windows 11 x64
- **GPU-0:** NVIDIA GeForce RTX 3050 6GB Laptop GPU (System 1 local Ollama only; `4,608 MB` cap)
- **iGPU:** Intel(R) UHD Graphics (UI/display offload)
- **RAM:** 16 GB (`~3 GB` headroom preserved)
- **Zero extra runtime deps required:** Uses `struct` `!I` length-prefixed canonical JSON framing (optional `msgpack` extra) and native Windows `ctypes` DPAPI (optional `keyring` extra).

## Verification Gate (Milestone 0)

Run from `win-ai-os/`:

```powershell
C:\SpriteAssistant\.venv\Scripts\ruff.exe check src tests
C:\SpriteAssistant\.venv\Scripts\mypy.exe src tests
C:\SpriteAssistant\.venv\Scripts\pytest.exe -q
```

## Milestone Status

| Milestone | Scope | Status |
| --- | --- | --- |
| **M0** | Audit, Upgrade, Threat Model, Configs, CI & Typed Scaffold | Complete |
| M1–M5 | IPC/Security Kernel, Daemon/Worker, Dual-LLM Brain, Perception/Execution, Skill Forge & Eval Gate | Planned |
