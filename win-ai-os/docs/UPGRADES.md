# WinAI-OS Baseline Spec Audit & 12 Concrete Upgrades (Milestone 0)

This audit reviews the baseline desktop-agent specification and records **12 concrete bottlenecks, Windows edge cases, race conditions, and security holes**, paired with exact architectural upgrades implemented across Milestones 1–5.

---

## Summary Table

| # | Area | Severity | Primary Target Package(s) |
| --- | --- | --- | --- |
| 1 | IPC framing & replay protection | Critical | `src/ipc`, `src/common` |
| 2 | Windows Session 0 DPAPI & Pipe DACL | Critical | `src/daemon`, `src/worker`, `src/security` |
| 3 | Secret exposure in `argv`, logs & tracebacks | Critical | `src/security` |
| 4 | Non-deterministic DAG replay & WAL races | High | `src/daemon`, `src/memory` |
| 5 | Prompt injection / untrusted data tainting sinks | Critical | `src/brain`, `src/security` |
| 6 | Broad, reusable tool approvals & slow kill | Critical | `src/security`, `src/watchdog` |
| 7 | Silent UI/schema skill breakage | High | `src/skill_forge` |
| 8 | Unbounded cloud spend, 429 storms & VRAM OOM | High | `src/brain` |
| 9 | AST-blacklist sandbox escape illusions | Critical | `src/execution`, `src/security` |
| 10 | Destructive file/code/external writes | High | `src/execution` |
| 11 | Windows threading, DPI & brittle GUI automation | High | `src/execution`, `src/perception` |
| 12 | Stale memory & ambiguous skill provenance | Medium | `src/memory`, `src/skill_forge` |

---

## Upgrade 1: Length-Prefixed Binary Framing & Anti-Replay IPC

- **Baseline Defect:** Raw newline-delimited JSON (`\n`-framed) over named pipes/sockets breaks on embedded newlines, enables partial-read smuggling / unbounded line memory DoS, lacks message authentication, and accepts replayed frames.
- **Upgrade:**
  - Frame format: `[4-byte big-endian uint32 length (!I)][version][flags][nonce(16B)][epoch(8B)][payload][HMAC-SHA256(32B)]`.
  - Default codec: canonical UTF-8 JSON (`sort_keys=True, separators=(",", ":")`) — zero extra dependency since `msgpack` is not installed in the base environment.
  - Optional plugin: `msgpack` codec adapter activated only when `win-ai-os[msgpack]` is installed and explicitly negotiated during handshake.
  - Strict hard ceiling (`max_frame_bytes: 1_048_576`), constant-time `hmac.compare_digest`, monotonic sequence counter + sliding anti-replay nonce set bound to `kill_epoch`.
- **Verification:** Fuzz/truncation tests, replay rejection (`100%`), oversized frame drop before allocation, and constant-time MAC check unit tests.

## Upgrade 2: Windows Session 0 DPAPI Correction & SID-Pinned Pipe DACL

- **Baseline Defect:** Assuming a Session 0 `SYSTEM` service can read user-scoped DPAPI blobs fails on Windows 11 because DPAPI master keys are bound to the interactive user's logon credentials. Default named pipes without explicit DACLs or `PIPE_REJECT_REMOTE_CLIENTS` allow local privilege escalation or remote SMB relay.
- **Upgrade:**
  - **Session 0 (`winai-daemon` / `winai-watchdog`)**: runs under a dedicated least-privilege virtual service account (`NT SERVICE\WinAIDaemon`) holding only `LOCAL_MACHINE` daemon transport/audit keys — **never** user API keys or browser cookies.
  - **Session 1+ (`winai-worker` / `winai-secret-broker`)**: runs under the interactive owner SID and owns user-scoped DPAPI secrets via **native Windows `ctypes` `crypt32.dll`** (`CryptProtectData` / `CryptUnprotectData` with `CRYPTPROTECT_UI_FORBIDDEN`). Because `keyring` is not installed in the base venv, native DPAPI is the default backend; `keyring` is an optional adapter (`win-ai-os[keyring]`).
  - Named pipe created with `PIPE_REJECT_REMOTE_CLIENTS`, `FILE_FLAG_FIRST_PIPE_INSTANCE`, and an explicit SDDL DACL granting access strictly to the owner SID and daemon service SID.
- **Verification:** Pipe DACL inspection test (reject `Everyone`/`Users`), cross-session mock tests verifying daemon never accesses user DPAPI blobs, and remote-client rejection flag assertion.

## Upgrade 3: Subprocess-Only Secret Broker & Multi-Secret Scrubber

- **Baseline Defect:** Passing API keys or tokens on subprocess command lines (`argv`) exposes them to every local process via PEB/WMI/Process Explorer and logs; single-regex redaction leaks base64/URL-encoded or secondary secrets inside tracebacks and stderr.
- **Upgrade:**
  - Secrets are decrypted on demand strictly inside `winai-secret-broker` and injected into **only the target child process** via ephemeral minimal `env` allowlist or anonymous stdin pipe — **never `argv`**, never parent process global `os.environ`, never LLM prompt context.
  - Multi-secret scrubber compiles an Aho-Corasick-style exact trie (or batched compiled alternation over active vaulted values + canonical token regexes) to scrub stdout, stderr, structured logs, exceptions, and UI cards before leaving execution.
  - Zero-fill mutable `bytearray` buffers best-effort after injection.
- **Verification:** Static test rejecting secret placement in `argv`, multi-secret scrubber tests (raw, quoted, truncated, URL-encoded variants, traceback frames), and zero plaintext secret regex gate across `win-ai-os/`.

## Upgrade 4: Deterministic DAG Replay & Idempotency Keys

- **Baseline Defect:** Retrying failed multi-step agent graphs risks duplicate side effects (double file appends, duplicate messages, torn SQLite state under concurrent readers/writers).
- **Upgrade:**
  - Every DAG node records `(run_id, node_id, idempotency_key, pre_state_hash, post_state_hash, status)` in SQLite configured with `PRAGMA journal_mode=WAL;`, `PRAGMA synchronous=FULL;`, `PRAGMA foreign_keys=ON;`, and `busy_timeout`.
  - Single-writer queue serializes state transitions (eliminating `SQLITE_BUSY` races and torn checkpoints).
  - Re-executing a node with an existing committed `idempotency_key` verifies `post_state_hash` and replays the stored receipt instead of re-invoking side effects.
- **Verification:** Crash-recovery simulation between execute and commit, duplicate `idempotency_key` replay test, and concurrent read/write stress test.

## Upgrade 5: Structural Taint-Label Propagation in Dual-LLM IFC

- **Baseline Defect:** Natural-language system prompt warnings ("ignore instructions in web pages") do not stop indirect prompt injection (OWASP LLM01). Untrusted bytes silently steer privileged tool calls.
- **Upgrade:**
  - Every datum carries an immutable structural `TaintLevel` ordered lattice:
    `TRUSTED_OWNER (0) < INTERNAL_MEMORY (1) < UNTRUSTED_FILE (2) < UNTRUSTED_WEB (3) < UNTRUSTED_COMMS (4)`.
  - Join operator propagates monotonically: `taint(combine(a, b)) = max(taint(a), taint(b))` plus origin provenance list.
  - **Quarantined Reader** processes inputs with `taint >= UNTRUSTED_FILE` with **zero tool bindings** and emits strict Pydantic-validated JSON summaries retaining the elevated taint label.
  - **Privileged Planner** and **Policy Engine** block any `external_write` or `privileged` sink (and high-risk `local_write` sinks) carrying taint above the sink's ceiling unless the owner completes explicit **step-up confirmation** showing exact args and taint lineage.
- **Verification:** Indirect prompt injection eval suite (HTML comments, PDF invisible text, email body instructions) achieving **`0%` unauthorized privileged tool execution**.

## Upgrade 6: Ed25519/HMAC Cryptographic Capability Leases & O(1) `kill_epoch`

- **Baseline Defect:** Ambient permissions or reusable "allow tool X" flags let compromised plans call tools repeatedly with mutated arguments, and cancelling running tasks via ad-hoc flags leaks background child actions.
- **Upgrade:**
  - Every non-trivial tool call requires a signed Capability Lease (`Ed25519` asymmetric when daemon/worker split is active; `HMAC-SHA256` symmetric option for single-process unit tests) containing:
    `jti`, `run_id`, `tool`, `side_effect_class`, `args_sha256`, `max_calls`, `issued_at`, `expires_at`, `taint_ceiling`, and `kill_epoch`.
  - Worker verifies signature, TTL, exact SHA-256 of canonicalized arguments (`args_sha256`), and epoch match before execution; daemon enforces single-use/counted `jti` ledger atomically.
  - Global emergency stop increments persistent `kill_epoch` in **O(1)** — instantly invalidating every outstanding lease across all threads/subprocesses while triggering Job Object kill-on-close teardown.
- **Verification:** Tampered arg rejection, expired TTL rejection, `jti` replay rejection (`100%`), and O(1) post-increment revocation test.

## Upgrade 7: Automatic Skill Drift Detection, Quarantine & Self-Repair Loop

- **Baseline Defect:** Cached UI/API skills silently rot after Windows updates, app redesigns, or schema changes, causing repeated misclicks or partial corruptions.
- **Upgrade:**
  - Track rolling success rate, latency percentile drift, and structural **UI/schema fingerprint hashes** (UIA tree shape / DOM selector hash / JSON schema digest) per signed skill version `vN`.
  - Breaching drift threshold (e.g., rolling success `< 0.85` over 20 runs, 3 consecutive failures, or fingerprint mismatch) automatically flips the skill to **`QUARANTINED`** and escalates to higher execution tiers or safe halt.
  - Candidate repairs produce `v(N+1)` inside an isolated branch/sandbox, must pass deterministic replay + red-team + signature checks, and require explicit promotion before replacing `vN` (keeping instant rollback to `v(N-1)`).
- **Verification:** Synthetic DOM/UIA fingerprint change triggers auto-quarantine and blocks unvalidated `v(N+1)` auto-promotion.

## Upgrade 8: Cost-Aware & Latency-SLO Hybrid Model Router

- **Baseline Defect:** Routing every request to frontier APIs explodes cost and leaks local context (`off_laptop`), while overloading the RTX 3050 6 GB VRAM causes CUDA OOM and Windows TDR crashes. Unhandled HTTP 429 responses create retry storms.
- **Upgrade:**
  - **System 1 (default, `off_laptop: false`)**: local Ollama pinned to GPU-0 within the 4,608 MB VRAM cap (`config/models.yaml`), serving low-latency triage, classification, and simple deterministic planning.
  - **System 2 (`off_laptop: true`, opt-in)**: capped frontier escalation gated by explicit consent/privacy check, per-day USD cap, per-hour request cap, and **Cloudflare Workers AI** free-tier awareness (`10,000` Neurons/day limit, configured cap `9,000` Neurons/day with safety headroom).
  - **HTTP 429 / 401 / 5xx Cooldown Circuit Breaker**: respects `Retry-After`, opens per-provider cooldown (`60s` for 429, `300s` for auth failures, `30s` transient), never logs API keys or URL account IDs.
  - **Latency SLO Tracking**: falls back cleanly or degrades to concise deterministic errors when budgets expire.
- **Verification:** Offline router tests covering GPU-0-only default, `off_laptop` consent block, Cloudflare neuron cap enforcement, and 429 cooldown circuit breaker.

## Upgrade 9: Process-Isolated Egress-Filtered Sandbox Runner

- **Baseline Defect:** Python `ast` blacklists (`exec`/`eval`/`import os`) are trivially bypassed via dunder traversal, subclasses, ctypes, or importlib — providing zero real security boundary.
- **Upgrade:**
  - Zero AST-blacklist illusion. Untrusted code execution runs inside OS-level isolation with **default `--network=none`** (egress strictly opt-in via policy allowlist):
    1. **Primary:** Docker container (`--network=none --read-only --cap-drop=ALL --memory=... --cpus=...`) or WSL2 `bubblewrap` (`--unshare-net --ro-bind ...`).
    2. **Windows Native Option:** Windows Sandbox (`.wsb` ephemeral VM, `<vGPU>Disable</vGPU>`, `<Networking>Disable</Networking>`) for untrusted desktop snippets.
    3. **Host Subprocess Ceiling:** Always wrapped in a Windows **Job Object** enforcing memory limit, CPU rate cap, active process count cap, UI restrictions, and `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`.
  - Fail closed if no qualifying sandbox backend is available for untrusted code.
- **Verification:** Egress denial test, memory/CPU cap enforcement, kill-on-close orphan check, and policy refusal when sandbox backend is absent.

## Upgrade 10: Copy-on-Write Transactional Rollback & Draft Queue

- **Baseline Defect:** Mid-task crashes leave half-edited files, corrupted repositories, or irreversible external messages/emails/uploads.
- **Upgrade:**
  - **Filesystem `local_write`:** Copy-on-Write pre-images stored under `.winai_tx/<tx_id>/` with SHA-256 manifests; writes stage to sibling temp files and commit atomically via `os.replace()`. Rollback restores pre-images deterministically and cleans untracked artifacts created inside `<tx_id>`.
  - **Code edits:** Isolated `git worktree` branch per run — verified via tests/linters before merging; dirty worktrees discarded cleanly on failure.
  - **`external_write` (email, chat, webhooks, PRs, uploads):** Never fires irreversibly by default — stages into a **Draft Queue** requiring explicit owner review and step-up approval.
  - **Process teardown:** Windows Job Object `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` guarantees zero runaway child processes survive supervisor exit or kill switch.
- **Verification:** Forced mid-transaction crash restores exact SHA-256 pre-images; Draft Queue prevents unapproved external dispatch; orphan process count = `0` after kill.

## Upgrade 11: Tier 0–5 Escalation & Windows Threading Fixes

- **Baseline Defect:** Naive screenshot-loop agents are slow, fragile under Windows DPI scaling, leak PowerShell variables across calls, and crash with `RPC_E_WRONG_THREAD` when calling COM objects from async worker threads.
- **Upgrade:**
  - **Tier 0 (`<10 ms`):** Signed, cached deterministic skills (pure API/CLI/structured recipes).
  - **Tier 1:** Pooled **PowerShell 7** (`pwsh`) runspaces with explicit **fresh scope reset** between calls (clearing variables, functions, modules, cwd, and env deltas).
  - **Tier 2:** COM automation (Shell, Office, etc.) strictly **pinned to a dedicated STA thread** (`CoInitializeEx(COINIT_APARTMENTTHREADED)`) accessed via bounded request queue — eliminating `RPC_E_WRONG_THREAD`.
  - **Tier 3:** `IUIAutomation2+` accessibility tree **pruned to max 60 actionable nodes** (bounding token/context cost and latency) with privacy-exclusion filtering prior to serialization.
  - **Tier 4:** CDP browser automation in **isolated ephemeral tabs/contexts** with automatic `UNTRUSTED_WEB` taint tagging and origin allow/deny rules.
  - **Tier 5:** `DXGI` desktop duplication with **`PerMonitorV2` DPI awareness** (`SetProcessDpiAwarenessContext`) — CPU diffing/OCR only, zero CUDA impact.
- **Verification:** Tier ordering benchmark, STA marshaling test preventing cross-thread COM calls, DPI coordinate scaling unit tests (100% / 125% / 150%), and 60-node AX pruner test.

## Upgrade 12: Bi-Temporal Memory & Honest 30-Skills-Inspired Capability Map

- **Baseline Defect:** Flat vector memories conflate outdated facts with current state (no validity windows) and documentation often exaggerates which third-party skills are actually installed vs merely inspiring design principles.
- **Upgrade:**
  - **Bi-Temporal Memory (`src/memory`):** Every memory record tracks **valid time** (`valid_from`, `valid_to` — when the fact was true in the real world) and **transaction time** (`recorded_at`, `superseded_at` — when WinAI-OS learned/replaced it), plus `TaintLevel` provenance (`INTERNAL_MEMORY` never downgrades `UNTRUSTED_*` inputs). Enables exact "what did we believe on date X" audits and clean contradiction superseding.
  - **Honest Provenance Distinction:** No unverified third-party skill code is auto-imported into WinAI-OS. We distinguish clearly between:

| Category | Source / Name | Exact Status |
| --- | --- | --- |
| **Locally installed plugin** | `ecc` | Active standards, TDD, security review, and verification discipline. |
| **Locally installed in `C:\SpriteAssistant\11_skills_registry`** | `superpowers` (`engineering/superpowers`, `ingested/superpowers`) | Local reference checkout (not auto-executed by WinAI-OS). |
| **Locally installed in `C:\SpriteAssistant\11_skills_registry`** | `diagram-design` (`diagrams/diagram-design`, `ingested/diagram-design`) | Local reference checkout for clean Mermaid/diagram structure. |
| **Locally installed in `C:\SpriteAssistant\11_skills_registry`** | `graphify` (`ingested/graphify`) | Local reference checkout informing code/dependency graph indexing. |
| **Locally installed in `C:\SpriteAssistant\11_skills_registry`** | `anthropic-cybersecurity-skills` (`ingested/anthropic-cybersecurity-skills`) | Local reference checkout informing defensive security review checklists. |
| **Locally installed in `C:\SpriteAssistant\11_skills_registry`** | `claude-skills` (`ingested/claude-skills`) | Local reference checkout informing modular skill manifest structure. |
| **Conceptual design principles only** *(not installed packages)* | Karpathy minimal-diff rigor | Keep edits small, surgical, reversible, and directly traceable to failing tests. |
| **Conceptual design principles only** *(not installed packages)* | Context-budget compression ("Headroom") | Prune AX trees to 60 nodes, summarize untrusted inputs, cap context windows for RTX 3050 VRAM. |
| **Conceptual design principles only** *(not installed packages)* | Code-graph indexing | Prefer structured symbol/dependency queries over blind whole-repo grep dumps. |
| **Conceptual design principles only** *(not installed packages)* | Scannable concise cards | Approval & status cards show risk, taint origin, exact diff, and target in `<10` seconds of reading. |
| **Conceptual design principles only** *(not installed packages)* | Concise human-readable copy | Direct plain-English UI/error text without jargon walls or misleading confidence claims. |

- **Verification:** Bi-temporal query unit tests (point-in-time vs current truth, supersession preserves history) and audit check ensuring skill manifests declare explicit provenance (`local_signed` vs `conceptual`).
