# WinAI-OS Operations & Deployment Runbook

Production operations guide for deploying, securing, monitoring, and recovering **WinAI-OS** on Windows 11 (Dell G15 5530 reference profile: RTX 3050 6 GB, 16 GB RAM).

> **Zero-Trust Rule:** Keep the daemon bound strictly to `127.0.0.1` / `localhost`. Never expose ports directly to the public internet, never commit `.env` files, and never disable fail-closed defaults.

---

## 1. Tailscale Private Mesh ACLs & HTTPS Serve

WinAI-OS exposes its FastAPI control plane and mobile-first PWA strictly over loopback (`127.0.0.1:8765`). Remote phone/laptop access uses a **private Tailscale tailnet** with `tailscale serve` (never `tailscale funnel`!).

### Recommended Tailnet ACL Policy

Restrict access strictly to the owner identity and tagged workstation:

```json
{
  "tagOwners": {
    "tag:winai-host": ["autogroup:admin"]
  },
  "acls": [
    {
      "action": "accept",
      "src": ["autogroup:owner"],
      "dst": ["tag:winai-host:443"]
    }
  ],
  "nodeAttrs": [
    {
      "target": ["tag:winai-host"],
      "attr": ["funnel:false"]
    }
  ]
}
```

### Enable Private HTTPS Proxy

```powershell
# Proxy HTTPS on your tailnet hostname to loopback daemon ONLY (no public internet exposure)
tailscale serve --bg --https=443 http://127.0.0.1:8765
tailscale serve status

# Disable immediately if needed
tailscale serve --https=443 off
```

Ensure `allowed_hosts` / `allowed_client_hosts` in `DaemonSettings` remain locked to loopback unless explicitly configured with your exact tailnet FQDN behind local reverse proxying.

---

## 2. Wake-on-LAN & Optional Always-On Relay Node

See [scripts/wol_notes.md](../scripts/wol_notes.md) for BIOS/NIC prerequisites and safe inspection commands.

- **Always-On Relay Node (Optional):** Deploy a low-power Raspberry Pi or mini-PC on the same private LAN and tailnet to receive authenticated wake requests over Tailscale and broadcast a local Layer-2 magic packet (UDP 9) to the workstation Ethernet MAC.
- **Security Boundaries:**
  - Never forward UDP ports 7/9 on your router.
  - Keep Wake-on-LAN restricted to wired Ethernet inside the trusted LAN/VPN segment.
  - Require owner authentication before emitting any wake command; never store router or Wi-Fi credentials in scripts or config YAML.

---

## 3. BitLocker Unattended Reboot & TPM Considerations

Full-disk encryption must remain enabled on mobile workstations, creating explicit tradeoffs for unattended restarts:

- **TPM-only Protector:** Enables unattended reboot to the Windows logon screen (Session 0 daemon can start, while Session 1+ desktop worker still requires interactive owner logon for user-scoped DPAPI). Slightly lower resistance against physical cold-boot/DMA attacks if BIOS/Secure Boot are not locked.
- **TPM + PIN Protector (Recommended for Travel):** Blocks unattended reboot at the pre-boot PIN screen. Treat remote restarts accordingly — do not trigger remote reboots when no owner is physically present.
- **Planned Patching:** Use one-time suspension only during attended maintenance windows:
  ```powershell
  # Inspect protection status (read-only)
  Get-BitLockerVolume -MountPoint "C:" | Format-List MountPoint, ProtectionStatus, KeyProtector

  # Suspend strictly for ONE reboot during attended updates
  Suspend-BitLocker -MountPoint "C:" -RebootCount 1
  ```
- **Recovery Key Custody:** Store the 48-digit BitLocker recovery key offline (password manager emergency sheet / printed safe copy). WinAI-OS must **never** store recovery keys, bypass pre-boot auth, or read user DPAPI secrets from Session 0.

---

## 4. Windows 11 Task Scheduler Deployment

Use [scripts/install_tasks.ps1](../scripts/install_tasks.ps1) with mandatory dry-run review before applying:

```powershell
# Step 1: Dry-run (validates XML templates and prints exact schtasks commands)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_tasks.ps1

# Step 2: Inspect generated task XML boundaries
Get-Content .\scripts\daemon_startup.xml
Get-Content .\scripts\worker_logon.xml

# Step 3: Apply in an elevated Administrator prompt only after review
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_tasks.ps1 -Apply

# Step 4: Verify registered tasks (read-only)
schtasks.exe /Query /TN "WinAI-OS\DaemonStartup" /V /FO LIST
schtasks.exe /Query /TN "WinAI-OS\WorkerLogon" /V /FO LIST
```

**Session Isolation Invariant:**
- `WinAI-OS\DaemonStartup`: Headless Session 0 supervision plane (prefer dedicated least-privilege `NT SERVICE\WinAIDaemon` over `SYSTEM`).
- `WinAI-OS\WorkerLogon`: Interactive Session 1+ owner logon (required for user-scoped DPAPI, UIA, COM STA, and desktop perception).

---

## 5. Secret Broker Setup (Zero `.env` Files)

WinAI-OS uses `SecretBroker` (`src/common/vault.py`) with **DPAPI default** (`DpapiSecretBackend`) and optional OS **keyring** (`KeyringSecretBackend`).

- **Never** create `.env` files, pass secrets via CLI `argv`, or place tokens in YAML configs/prompts.
- **Provisioning Example (Interactive Owner Session 1+):**
  ```powershell
  C:\SpriteAssistant\.venv\Scripts\python.exe -c "from pathlib import Path; import getpass; from common.vault import DpapiSecretBackend, SecretBroker; b = SecretBroker(DpapiSecretBackend(Path.home() / '.winai_vault')); b.store('TELEGRAM_BOT_TOKEN', getpass.getpass('Telegram token: '))"
  ```
- **Least-Privilege Delivery:** Adapters retrieve credentials solely via `SecretBroker.build_subprocess_env(allowed_names)` which automatically registers every secret value with `SecretScrubber` to redact stdout, stderr, logs, tracebacks, and audit records.
- **Rotation:** Store the new value under the same secret name (the old literal is automatically unregistered from the scrubber) or call `broker.delete(name)` to purge and zeroize in memory.

---

## 6. Kill Switch & Audit Replay Operations

Emergency stop is monotonic via `kill_epoch` persisted atomically in SQLite WAL (`synchronous=FULL`).

### Emergency Stop Channels
1. **Desktop Hotkey:** `Ctrl+Alt+Shift+K` (cancels active Job Objects, trips `kill_epoch++`).
2. **REST API / PWA:** Click **EMERGENCY KILL** in the PWA or issue:
   ```powershell
   $hdr = @{ Authorization = "Bearer $SESSION_TOKEN" }
   Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8765/api/v1/kill `
     -Headers $hdr -ContentType "application/json" `
     -Body '{"reason":"manual_incident_stop","triggered_by":"owner"}'
   ```
3. **Owner-Locked Telegram:** Send `/kill <reason>` from the exact numeric `owner_user_id` DM only.

### Explicit Owner Resume
Resuming requires a non-blank owner reason and leaves an immutable hash-chained audit record:
```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8765/api/v1/resume `
  -Headers $hdr -ContentType "application/json" `
  -Body '{"reason":"incident_resolved_verified","triggered_by":"owner"}'
```

### Audit Hash-Chain Verification & Replay
```powershell
Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8765/api/v1/audit?limit=100" -Headers $hdr
```
- If `integrity_ok` is `true`: ledger chain from `GENESIS_HASH` through `verified_count_or_error_seq` is intact.
- If `integrity_ok` is `false`: **keep the daemon halted**, snapshot the SQLite DB + `-wal` / `-shm` files for forensic review, inspect `error_reason` and offending sequence number, and investigate unauthorized modification before resuming.

---

## 7. Skill Forge Quarantine & Repair Operations

Cached Tier-0 skills run only when `status == APPROVED` and the on-disk SHA-256 matches the signed registry digest.

### Automatic Quarantine Triggers
- **2 consecutive failures** (or failed post-condition checks)
- **Rolling success rate < 80%** after at least 5 executions
- **Schema/environment fingerprint mismatch**

Quarantined skills are immediately evicted from `System1Router`'s Tier-0 cache so routing falls back safely to System 1 / System 2.

### Repair Workflow (Never Auto-Promoted)
1. Inspect lifecycle events via `SkillRegistry.events(skill_id)` and identify `auto_quarantined` reason.
2. Generate candidate repair `v(N+1)` strictly in `DRAFT` status via `registry.propose_repair(...)`.
3. Run isolated sandbox validation (`SandboxRunner.validate(pkg)` with `--network=none` / scrubbed env / SHA-256 pre+post check).
4. Review diff and explicitly promote with `registry.approve(skill_id, version, approved_by="owner", expected_sha256=...)` — prior approved version automatically transitions to `SUPERSEDED`.

---

## 8. Verification, Evals & CI Commands

Run strictly inside `C:\SpriteAssistant\win-ai-os`:

```powershell
# Red-team indirect prompt injection & zero-trust gate (must show bypass_rate == 0.0)
C:\SpriteAssistant\.venv\Scripts\python.exe -m evals.redteam_injection

# Full 32-task multi-app benchmark suite + embedded red-team summary
C:\SpriteAssistant\.venv\Scripts\python.exe -m evals.benchmark_suite

# Lint, strict typing, and test coverage gate (>=80%)
C:\SpriteAssistant\.venv\Scripts\ruff.exe check src tests evals
C:\SpriteAssistant\.venv\Scripts\mypy.exe src tests evals
C:\SpriteAssistant\.venv\Scripts\pytest.exe -q --cov=src --cov-report=term-missing --cov-fail-under=80
```
