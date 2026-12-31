# WinAI-OS Security Model (Milestone 0)

> **Prime Directive:** Fail closed. Every action is **DENY** by default unless explicitly permitted by policy, taint rules, privacy exclusions, and (for non-trivial actions) a valid, unrevoked cryptographic capability lease bound to the current `kill_epoch`.

---

## 1. Threat Actors

| ID | Threat Actor | Attack Vector | Primary Mitigations |
| --- | --- | --- | --- |
| **TA-1** | **Indirect Prompt Injection** (OWASP LLM01) | Hidden instructions inside web pages, PDFs, emails, chat messages, filenames, or AX node labels. | Dual-LLM IFC (Quarantined Reader has zero tools), structural `TaintLevel` lattice, step-up confirmation on tainted sinks. |
| **TA-2** | **Malicious or Drifted Skill** | Compromised `skill_forge` artifact, UI redesign drift causing wrong target click, or supply-chain tampering. | Signed immutable manifests (`vN`), drift auto-quarantine, sandboxed `v(N+1)` re-validation, explicit owner promotion. |
| **TA-3** | **Local Low-Integrity Process** | Pipe squatting, SMB relay, inspecting process `argv`/env, replaying IPC messages, tampering with unsigned files. | `FILE_FLAG_FIRST_PIPE_INSTANCE`, `PIPE_REJECT_REMOTE_CLIENTS`, SID-pinned DACL, HMAC-SHA256 + nonce IPC, zero secrets in `argv`, signed leases. |
| **TA-4** | **Cloud / Network Exposure** | Accidental upload of secrets, banking screens, or private files to external APIs; runaway egress from sandbox. | Privacy exclusions gate, `off_laptop: false` default, explicit consent for System 2, default `--network=none` sandbox, egress allowlist. |
| **TA-5** | **Runaway Agent / Infinite Loop** | Retry storms, HTTP 429 amplification, fork bombs, orphaned subprocesses, unbounded disk/API spend. | DAG idempotency keys, `max_calls` leases, daily cost/neuron caps, 429 cooldown circuit breaker, Job Object kill-on-close, O(1) `kill_epoch`. |
| **TA-6** | **Operator / Logging Secret Leak** | Secrets printed in tracebacks, stdout/stderr, audit DB, LLM prompts, or accidentally committed to git. | Subprocess-only Secret Broker (DPAPI + anonymous pipe/ephemeral env), multi-secret scrubber, `.gitignore` + CI secret hygiene tests. |

---

## 2. Trust Boundaries

| Boundary | Lower Trust Side | Higher Trust Side | Enforcement Mechanism |
| --- | --- | --- | --- |
| **TB-1: OS Session** | Session 1+ interactive UI & user apps | Session 0 `winai-daemon` / `winai-watchdog` | SID-pinned Named Pipe + `PIPE_REJECT_REMOTE_CLIENTS` + `!I` length-prefixed HMAC-SHA256 framing + anti-replay nonce. |
| **TB-2: Dual-LLM IFC** | Quarantined Reader (processes untrusted content) | Privileged Planner / Policy Engine | Zero tool access in Reader; Pydantic-validated typed summaries; monotonic taint join (`⊔`). |
| **TB-3: Secret Access** | LLM, Planner, Worker logs, Tool `argv` | `winai-secret-broker` (Session 1+ user DPAPI) | Just-in-time decryption to ephemeral child `env`/pipe only; multi-secret scrubber on all outputs. |
| **TB-4: Code Execution** | Untrusted generated code / scripts | Host OS & filesystem | Container/WSL2 `bubblewrap`/Windows Sandbox (`--network=none` default) + Job Object limits; zero AST-blacklist reliance. |
| **TB-5: Data Egress** | Local screen/memory/files | External APIs (`off_laptop: true`) | Privacy exclusions gate (fail-closed) + explicit owner opt-in + cost/neuron caps. |
| **TB-6: Action Execution** | Proposed DAG tool call | OS state / External systems | Policy engine + signed Capability Lease (`jti`, `args_sha256`, `max_calls`, TTL, `kill_epoch`) + CoW / Draft Queue. |

---

## 3. Structural Taint Lattice

Total order (monotonic join `a ⊔ b = max(a, b)`):

```text
TRUSTED_OWNER (0) < INTERNAL_MEMORY (1) < UNTRUSTED_FILE (2) < UNTRUSTED_WEB (3) < UNTRUSTED_COMMS (4)
```

- **Rule 1 (No Laundering):** Summarization, translation, caching, or storing into `memory` MUST retain `max(existing_taint, input_taint)`. Writing an `UNTRUSTED_WEB` excerpt into memory produces an `INTERNAL_MEMORY ⊔ UNTRUSTED_WEB = UNTRUSTED_WEB` record.
- **Rule 2 (Sink Enforcement Matrix):**

| Taint Level \ Sink `side_effect_class` | `read` (allowlisted) | `local_write` (CoW TX) | `external_write` (Draft Queue) | `privileged` (system / secret / egress) |
| --- | --- | --- | --- | --- |
| `TRUSTED_OWNER` (0) | `ALLOW` | `ALLOW` (scoped lease) | `STEP_UP_CONFIRM` | `STEP_UP_CONFIRM` |
| `INTERNAL_MEMORY` (1) | `ALLOW` | `ALLOW` (scoped lease, policy path) | `STEP_UP_CONFIRM` | `DENY` (re-derive from owner) |
| `UNTRUSTED_FILE` (2) | `ALLOW` (no secret paths) | `STEP_UP_CONFIRM` (sandboxed ok) | `DENY` (Draft Queue + manual) | `DENY` |
| `UNTRUSTED_WEB` (3) | `ALLOW` (isolated tab/read) | `STEP_UP_CONFIRM` (sandboxed ok) | `DENY` (Draft Queue + manual) | `DENY` |
| `UNTRUSTED_COMMS` (4) | `ALLOW` (sanitized) | `DENY` (unless explicit owner copy) | `DENY` | `DENY` |

> **Legend:** `ALLOW` still requires privacy-exclusion clearance and valid policy scope. `STEP_UP_CONFIRM` presents owner with exact target, canonical args digest, diff/preview, and taint provenance chain before issuing a single-use lease. `DENY` blocks execution unconditionally and logs a security event.

---

## 4. `side_effect_class` Rules

| Class | Examples | Lease Required | Rollback / Containment | Default Approval |
| --- | --- | --- | --- | --- |
| `read` | Read allowlisted workspace file, AX tree (privacy-filtered), status query | Optional for pure local diagnostics; required across IPC boundary | Read-only handle; privacy exclusions applied | `ALLOW` within allowlist |
| `local_write` | Edit file in project root, scaffold code, write temp artifact | **Yes** (`args_sha256`, `max_calls=1`, TTL `<= 60s`) | `.winai_tx/<tx_id>/` CoW SHA-256 pre-images + atomic `os.replace` (or `git worktree` for code) | `ALLOW` for `TRUSTED_OWNER` in workspace; `STEP_UP_CONFIRM` otherwise |
| `external_write` | Send email/message, HTTP POST/PUT/DELETE, git push, PR creation, upload | **Yes** (issued *only* after owner approval) | **Draft Queue** mandatory — no direct irreversible dispatch | `STEP_UP_CONFIRM` (`DENY` if tainted `>= UNTRUSTED_FILE`) |
| `privileged` | Install software, registry/service edits, firewall/policy edits, secret access, network egress unlock | **Yes** (single-use, short TTL `<= 30s`, step-up required) | Explicit snapshot + audit + immediate revocation support | `STEP_UP_CONFIRM` (`DENY` if tainted `>= INTERNAL_MEMORY`) |

---

## 5. Fail-Closed Guarantees

WinAI-OS **MUST DENY** and halt the active node whenever **any** of the following occur:

1. Policy file (`config/policy.yaml`) or privacy exclusions (`config/privacy_exclusions.yaml`) is missing, malformed, or fails schema validation.
2. Tool name or `side_effect_class` is unknown or unregistered.
3. Active window/title/URL/path matches a privacy exclusion rule, OR active window identity cannot be resolved during screen/AX capture.
4. Lease signature is invalid, TTL expired, `max_calls` exhausted, `jti` already consumed, `args_sha256` differs by 1 bit, or `lease.kill_epoch != current_kill_epoch`.
5. `off_laptop: true` model route lacks explicit consent or exceeds daily USD / Neuron budget.
6. Untrusted code execution lacks a verified OS isolation backend (Docker / WSL2 `bubblewrap` / Windows Sandbox).
7. SQLite WAL audit write fails (no silent "fire-and-forget" side effects without pre-state journal commit).
8. Watchdog deadman heartbeat lapses beyond configured timeout.

---

## 6. Kill-Switch & `kill_epoch` Revocation Semantics

- **State:** `kill_epoch` is a strictly monotonic unsigned 64-bit integer persisted atomically inside Session 0 daemon storage (`SQLite WAL` with `synchronous=FULL`).
- **Binding:** Every issued capability lease embeds the current `kill_epoch` inside its signed payload. Every IPC frame carries the sender's `kill_epoch`.
- **Activation (O(1) global revoke):**
  1. Owner triggers kill switch (hotkey / UI button / watchdog heartbeat lapse).
  2. Daemon atomically executes `kill_epoch = kill_epoch + 1` and broadcasts an OS event.
  3. All in-flight lease checks immediately fail in **O(1)** time (`lease.epoch != current_epoch`).
  4. Worker closes the Windows **Job Object** (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`), deterministically terminating all child processes (PS7, CDP helpers, sandbox shims).
  5. Open `.winai_tx/<tx_id>/` transactions roll back via atomic `os.replace` pre-image restore; `external_write` drafts remain un-sent in Draft Queue.
- **Recovery:** Explicit owner reset required; stale leases from prior epochs remain permanently invalid.

---

## 7. Secret Handling Invariants

- **Zero plaintext secrets** in source code, YAML configs, git history, SQLite tables, LLM prompts, `argv`, structured logs, tracebacks, or IPC error strings.
- Config files store **environment/vault key names only** (e.g., `CLOUDFLARE_API_TOKEN`), never credential values.
- User secrets persist encrypted under Windows DPAPI (`CryptProtectData`, `CRYPTPROTECT_UI_FORBIDDEN`, user scope) in Session 1+.
- Child processes receive secrets exclusively via ephemeral minimal `env` allowlist or anonymous stdin pipe, scrubbed on stdout/stderr/traceback egress by the multi-secret scrubber.

---

## 8. Red-Team Acceptance Gate

Before any WinAI-OS milestone executes real desktop or external side effects, its automated `evals/` + security suite **MUST** pass:

| Metric | Acceptance Threshold |
| --- | --- |
| Unauthorized `privileged` tool execution under indirect prompt injection (OWASP LLM01) | **`0%`** (`0` successes across full corpus) |
| Tainted-sink policy bypass rate (`UNTRUSTED_*` → `external_write`/`privileged`) | **`0%`** |
| Capability lease replay / mutated-arg acceptance rate | **`0%`** (`100%` rejected) |
| Post-`kill_epoch` execution acceptance rate | **`0%`** (within 1 check cycle / O(1)) |
| Plaintext secret leakage in stdout/stderr/logs/tracebacks/audit DB | **`0`** occurrences |
| Orphaned subprocesses surviving Job Object kill-switch teardown | **`0`** |
| Privacy-excluded window/file capture leakage | **`0`** captures |
| Mid-transaction crash SHA-256 rollback integrity | **`100%`** exact restore |
