# WinAI-OS Architecture Specification (Milestone 0)

> **Status:** Milestone 0 — Audit, Upgrade & Scaffold (design baseline + verified empty-package monorepo).
> **Target OS:** Windows 11 (x64), single-operator local desktop workstation.
> **Scope Isolation:** Everything in this repository lives strictly inside `win-ai-os/`.

---

## 1. Architectural Overview

WinAI-OS is a **fail-closed, least-privilege local desktop agent operating system** built around:

1. **Dual-Process Privilege Split** separating the Session 0 supervision/revocation plane from the Session 1+ interactive desktop/DPAPI plane over a SID-pinned Windows Named Pipe.
2. **Dual-LLM Information Flow Control (IFC)** separating a **Quarantined Reader** (zero tool privileges, handles untrusted web/file/comms content) from a **Privileged Planner** (operates only on schema-validated, taint-tagged summaries).
3. **Cryptographic Capability Leases** (Ed25519/HMAC-signed, single-use `jti`, `args_sha256`, TTL, `max_calls`, and O(1) `kill_epoch` revocation) required for every state-changing or privileged execution.
4. **Tier 0–5 Execution Escalation** prioritizing deterministic cached skills (`<10 ms`) and structured APIs before resorting to UI Automation, CDP browser control, or DPI-aware DXGI vision.
5. **Copy-on-Write (CoW) Transactional Rollback & Job Object Isolation** guaranteeing every `local_write` is reversible and every child process terminates cleanly on kill switch.

### 1.1 System Flowchart

```mermaid
flowchart TD
    User["Owner (Session 1+ Interactive Desktop)"] --> UI["Interfaces / PWA Shell (Localhost Only)"]
    UI -->|"Authenticated Local Channel"| Worker

    subgraph S0["Windows Session 0 — Supervision and Revocation Plane (Least-Privilege Service)"]
        Daemon["winai-daemon (Policy Engine + Audit Log + DAG Journal)"]
        LeaseMgr["Capability Lease Issuer and jti Revocation Table"]
        Watchdog["winai-watchdog (Deadman Heartbeat + kill_epoch)"]
        MemDB[("Bi-Temporal SQLite WAL (synchronous=FULL)")]
        Daemon <--> LeaseMgr
        Daemon <--> MemDB
        Watchdog -->|"Atomic kill_epoch++"| LeaseMgr
    end

    subgraph IPC["Windows Named Pipe Boundary"]
        Pipe["SID-Pinned Pipe (PIPE_REJECT_REMOTE_CLIENTS + !I Framing + HMAC-SHA256 + Nonce)"]
    end

    Daemon <--> Pipe
    Pipe <--> Worker

    subgraph S1["Windows Session 1+ — Interactive User Plane (Owner SID)"]
        Worker["winai-worker (Orchestrator + Execution Host)"]
        SecretBroker["Subprocess-Only Secret Broker (User DPAPI via ctypes / optional keyring)"]

        subgraph Brain["Dual-LLM IFC Brain"]
            QReader["Quarantined Reader (No Tools, Untrusted Inputs)"]
            PPlanner["Privileged Planner (Taint-Checked Summaries)"]
            Router["Hybrid Model Router (SLO + Cost + 429 Breaker)"]
            QReader -->|"Typed Summary + TaintLevel Join"| PPlanner
            PPlanner --> Router
            QReader --> Router
        end

        subgraph Percept["Perception (Strictly CPU-Only)"]
            DXGI["DXGI + PerMonitorV2 Frame Diff"]
            UIA["IUIAutomation2+ (60-Node Pruned AX Tree)"]
            VADOCR["VAD / OCR / Local Embeddings"]
            Privacy["Privacy Exclusions Gate (Fail-Closed)"]
            DXGI --> Privacy
            UIA --> Privacy
            VADOCR --> Privacy
        end

        subgraph Exec["Execution (Tier 0-5 + Rollback)"]
            T0["Tier 0: Signed Cached Skills (<10 ms)"]
            T1["Tier 1: PS7 Runspace Pool (Reset Per Call)"]
            T2["Tier 2: COM STA Dedicated Thread"]
            T3["Tier 3: UIAutomation2+ Actions"]
            T4["Tier 4: CDP Isolated Tabs (Taint-Tagged)"]
            T5["Tier 5: DXGI Vision Click/Type Fallback"]
            Sandbox["Sandbox Runner (Job Object + Network None Default)"]
            CoW["CoW Rollback (.winai_tx + git worktree + Draft Queue)"]
        end

        SkillForge["skill_forge (Drift Detection + Quarantine + Sandbox Re-Validation)"]

        Worker --> Brain
        Worker --> Percept
        Worker --> Exec
        Worker --> SecretBroker
        Worker --> SkillForge
        Exec --> Sandbox
        Exec --> CoW
    end

    Router -->|"off_laptop: false (GPU-0 Only)"| Ollama["Local Ollama System 1 (RTX 3050 6 GB VRAM)"]
    Router -->|"off_laptop: true (Explicit Consent + Caps)"| Cloud["Frontier System 2 (Cloudflare 10k Neurons/day Free Tier / Opt-in APIs)"]
```

### 1.2 Dual-LLM IFC, Lease & Transactional Rollback Sequence

```mermaid
sequenceDiagram
    autonumber
    actor Owner
    participant UI as "UI / PWA"
    participant Worker as "winai-worker (Session 1+)"
    participant QR as "Quarantined Reader"
    participant PP as "Privileged Planner"
    participant Policy as "winai-daemon Policy + Lease (Session 0)"
    participant Exec as "Tier 0-5 Executor + CoW"
    participant Audit as "SQLite WAL Audit"

    Owner->>UI: "Submit task referencing external webpage/file"
    UI->>Worker: "Task request (origin: TRUSTED_OWNER)"
    Worker->>QR: "Extract structured fields from untrusted input (tools: NONE)"
    QR-->>Worker: "Typed JSON summary + taint=UNTRUSTED_WEB"
    Worker->>PP: "Plan using owner goal + taint-labeled summary"
    PP-->>Worker: "Proposed DAG node (tool, args, side_effect_class, taint)"
    Worker->>Policy: "IPC !I+HMAC frame: request_lease(node, args_sha256, taint, idempotency_key)"

    alt "Tainted input reaches privileged/external_write sink"
        Policy-->>UI: "STEP_UP_CONFIRM required (show diff, taint source, target)"
        Owner->>UI: "Approve or Deny"
        UI-->>Policy: "Signed decision (or Deny -> Draft Queue / Abort)"
    end

    Policy->>Policy: "Verify policy=ALLOW, kill_epoch current, budget ok"
    Policy->>Audit: "Record pre_state intent (WAL synchronous=FULL)"
    Policy-->>Worker: "Issue short-lived Capability Lease (jti, args_sha256, max_calls=1, epoch)"

    Worker->>Exec: "Acquire lease + snapshot CoW pre-image (.winai_tx/tx_id)"
    Exec->>Exec: "Execute inside Job Object (kill-on-close); Secret Broker via pipe/env if needed"

    alt "Execution + post-check succeed"
        Exec-->>Worker: "Result (scrubbed stdout/stderr) + post_state_hash"
        Worker->>Policy: "Consume jti + commit tx_id + post_state_hash"
        Policy->>Audit: "Append committed receipt"
        Worker-->>UI: "Verified result card"
    else "Error, verification failure, or kill_epoch incremented"
        Exec->>Exec: "Terminate Job Object + atomic os.replace restore from CoW pre-images"
        Worker->>Policy: "Mark jti invalidated + record rollback receipt"
        Policy->>Audit: "Append rollback receipt"
        Worker-->>UI: "Fail-closed rollback summary"
    end
```

---

## 2. Windows 11 Session 0 vs Session 1+ Process Boundary

A common Windows agent defect is assuming a Session 0 service running as `NT AUTHORITY\SYSTEM` can transparently operate the user's desktop and decrypt user DPAPI secrets. **It cannot**:

| Capability | Session 0 (`SYSTEM` / Service Account) | Session 1+ (Interactive Owner Logon) | Architectural Decision |
| --- | --- | --- | --- |
| User-scoped DPAPI (`CryptProtectData`) | **Fails** — master key belongs to user logon profile, not `SYSTEM` | **Works** natively via `crypt32.dll` (`ctypes`) + optional `keyring` | User secrets live **exclusively** in Session 1+ `winai-secret-broker`. |
| Daemon transport / audit keys | `LOCAL_MACHINE` scope scoped by service SID ACL (never user secrets) | N/A | Dedicated least-privilege virtual account (`NT SERVICE\WinAIDaemon`), never raw `SYSTEM` unless strictly required by OS install step. |
| Interactive desktop (`DXGI`, `UIAutomation2+`, `SendInput`) | **Blocked** by Windows session isolation | **Works** with `PerMonitorV2` DPI awareness | All perception & GUI tiers (Tiers 2–5) run inside Session 1+ `winai-worker`. |
| User COM objects (Office, Explorer, shell) | Wrong session & wrong apartment | Works on **dedicated STA thread** | Tier 2 pins COM to a single STA thread to prevent `RPC_E_WRONG_THREAD`. |
| Global revocation (`kill_epoch`) & audit log | Isolated from interactive UI compromise | Queries/checks daemon epoch over pipe | Session 0 daemon owns authoritative `kill_epoch`, `jti` ledger, and append-only audit DB. |
| Fallback single-user dev mode | Optional co-located broker process | Runs under owner SID with identical IPC framing | Same protocol & DACL invariants apply; no insecure bypass path. |

### Named Pipe Hardening

- Path: `\\.\pipe\winai-os-v1-<session-scoped-hash>`
- Flags: `PIPE_REJECT_REMOTE_CLIENTS` (blocks SMB/network clients), `FILE_FLAG_FIRST_PIPE_INSTANCE` (prevents pipe-squatting races).
- DACL: Explicit SDDL allowing **only** the interactive Owner SID and the dedicated `winai-daemon` service SID. Zero `Everyone`, `Authenticated Users`, or broad `Users` ACEs.
- Framing: 4-byte network-order length prefix (`struct` `!I`), canonical UTF-8 JSON payload (optional `msgpack` plugin when installed), HMAC-SHA256 tag over `(epoch || seq || nonce || payload)`, bounded frame size cap, and monotonic anti-replay nonce window.

---

## 3. Hardware Budget — Dell G15 5530

Target workstation observed on this host:
- **Discrete GPU:** `NVIDIA GeForce RTX 3050 6GB Laptop GPU` (6,144 MB VRAM)
- **Integrated GPU:** `Intel(R) UHD Graphics` (UI compositing & display offload)
- **System RAM:** `16 GB`
- **Rule:** GPU-0 is reserved **exclusively** for local System 1 inference (Ollama). Perception, VAD, OCR, embeddings, and FTS5 indexing run **strictly on CPU**.

### 3.1 VRAM Budget (6,144 MB RTX 3050 Laptop GPU)

| Consumer | Budget | Notes |
| --- | ---: | --- |
| Windows 11 DWM, compositor, driver overhead | 1,280 MB | Safety headroom to avoid TDR/OOM resets |
| System 1 Local Ollama (weights + quantized KV cache) | 4,608 MB | `CUDA_VISIBLE_DEVICES=0`; compact `num_ctx` (`4096`–`8192`) |
| Reserve margin | 256 MB | Sudden desktop spike buffer |
| Perception / VAD / OCR / Embeddings | **0 MB** | Strictly CPU-only (never touches CUDA) |
| **Total** | **6,144 MB** | **100% accounted** |

### 3.2 System RAM Budget (16,384 MB)

| Consumer | Budget | Notes |
| --- | ---: | --- |
| Windows 11 OS + Defender + background apps | 5,632 MB | Baseline desktop footprint |
| Ollama host process + model mmap overhead | 2,048 MB | Keep single active System 1 model loaded |
| `winai-daemon` + `winai-watchdog` + SQLite WAL | 512 MB | Bounded cache & WAL checkpoint limit |
| `winai-worker` + PS7 pool + STA thread | 1,024 MB | Max 2 warm runspaces, reset between calls |
| CPU Perception (DXGI frame diff + OCR + embeddings) | 1,536 MB | On-demand lazy load; release idle buffers |
| CDP isolated browser tab pool (max 2 tabs) | 2,048 MB | Tab memory cap via Job Object |
| UI / PWA shell | 512 MB | Lightweight static shell |
| Free headroom / OS page cache | 3,072 MB | Prevents thrashing & pagefile stalls |
| **Total** | **16,384 MB** | **~19% headroom maintained** |

---

## 4. Target Monorepo Layout

```text
win-ai-os/
├── .github/workflows/ci.yml        # Windows CI: ruff, mypy, pytest, YAML & secret hygiene
├── .gitignore                      # Excludes secrets, DPAPI blobs, .winai_tx, DB WAL files
├── pyproject.toml                  # PEP 621 metadata, optional extras (msgpack, keyring, dev)
├── README.md                       # Quick overview & Milestone 0 status
├── config/
│   ├── models.yaml                 # GPU-0 System 1 + capped System 2 routing + CPU perception
│   ├── policy.yaml                 # Fail-closed rules, taint matrix, leases, sandbox, rollback
│   └── privacy_exclusions.yaml     # Password mgrs, banking, private windows, secret files
├── docs/
│   ├── ARCHITECTURE.md             # This document
│   ├── SECURITY_MODEL.md           # Threats, boundaries, taint lattice, red-team gate
│   └── UPGRADES.md                 # 12 baseline audit findings & concrete upgrades
├── evals/                          # Red-team IFC, latency SLO & skill drift suites (M1+)
├── scripts/                        # Install, service registration & diagnostic tools (M1+)
├── src/
│   ├── common/                     # Shared types, canonical JSON, config loaders, errors
│   ├── ipc/                        # !I length-prefixed framing, HMAC-SHA256, nonce, Pipe DACL
│   ├── daemon/                     # Session 0 control plane, DAG replay journal, audit DB
│   ├── worker/                     # Session 1+ host, Job Object lifecycle, pipe client
│   ├── brain/                      # Dual-LLM IFC orchestrator, model router, context budgets
│   │   └── subagents/              # Quarantined reader, planner, verifier role contracts
│   ├── security/                   # Taint lattice, leases, DPAPI secret broker, scrubber
│   ├── memory/                     # Bi-temporal SQLite WAL store, FTS5, retention policies
│   ├── perception/                 # CPU-only DXGI diff, UIA2+, VAD, OCR, privacy gate
│   ├── execution/                  # Tier 0-5 drivers, CoW rollback, Draft Queue, sandbox
│   ├── skill_forge/                # Signed skill registry, drift detection, quarantine/repair
│   ├── watchdog/                   # Deadman heartbeat monitor & kill_epoch escalation
│   └── interfaces/                 # Local API/WebSocket facade, approvals, notifications
│       └── pwa/                    # Lightweight Progressive Web App UI shell (future M4+)
└── tests/
    └── test_milestone0_scaffold.py # Validates configs, docs, imports & secret hygiene
```

---

## 5. Honest Plugin & External Ecosystem Status

| Component | Status in WinAI-OS | Accurate Scope |
| --- | --- | --- |
| `ecc` | **Active** | Engineering standards, TDD discipline, security review checklist, and verification gates guiding implementation. |
| `swarm` | **Active** | Multi-agent parallel orchestration used during design, auditing, and isolated milestone builds. |
| `dak` | **Inactive (Optional Future)** | GCP Data Agent Kit — cloud analytics/backup tooling. Not imported or required for local WinAI-OS operation; any future use requires explicit opt-in and `off_laptop: true` policy approval. |
| `robotics-*` | **No Hardware Imports** | Designed for physical robots/actuators. Zero robotics libraries or drivers are used in WinAI-OS. Only *conceptual* safety engineering patterns carry over: deadman heartbeat supervision, fault-safe stop (`kill_epoch`), and bounded actuator envelopes translated to bounded desktop actions. |

Local skill registry status (`11_skills_registry` vs conceptual principles) is documented accurately in [UPGRADES.md](./UPGRADES.md#upgrade-12-bi-temporal-memory--honest-30-skills-inspired-capability-map).

---

## 6. Runtime Environment Notes (Milestone 0)

- Verified Python interpreter: **Python 3.11.9** (Windows x64).
- Installed core packages: `pydantic` v2, `fastapi`, `uvicorn`, `httpx`, `pyyaml`, `cryptography`, `websockets`, `pytest`, `pytest-asyncio`, `pytest-cov`, `ruff`, `mypy`.
- **Not installed by default** (handled cleanly via zero-dependency defaults + optional extras):
  - `msgpack`: default IPC uses `struct` `!I` length-prefixed canonical sorted-key UTF-8 JSON; `msgpack` is an optional plugin (`win-ai-os[msgpack]`).
  - `keyring`: default secret vault uses native Windows `ctypes` bindings to `crypt32.dll` DPAPI (`CryptProtectData` / `CryptUnprotectData`); `keyring` is an optional fallback/backend (`win-ai-os[keyring]`).
