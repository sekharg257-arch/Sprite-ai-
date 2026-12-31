"""Unified MCP-compatible execution mesh, CoW transactions, Draft Queue, and tier router."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from common.schemas import (
    SideEffectClass,
    TaintedValue,
    TaintLevel,
    ToolContract,
    canonical_json_bytes,
    join_taint,
    sha256_hex,
)
from common.telemetry import AuditStore
from security.lease_manager import LeaseError, LeaseManager, SignedLease
from security.policy_engine import (
    PolicyDecision,
    PolicyEngine,
    compute_args_sha256,
)

ToolFn = Callable[[Mapping[str, Any]], Any]
CheckFn = Callable[[Mapping[str, Any]], bool]
PostCheckFn = Callable[[Mapping[str, Any], Any], bool]
RollbackFn = Callable[[Mapping[str, Any], Any | None], None]
TargetPathsFn = Callable[[Mapping[str, Any]], Sequence[Path | str]]
LeaseFactoryFn = Callable[[int, str, Mapping[str, Any], SideEffectClass], SignedLease | None]


class ExecutionError(RuntimeError):
    """Base error raised by the execution layer."""


class SecurityDeniedError(ExecutionError):
    """Raised when policy, taint, or lease verification blocks execution (never escalated)."""


class TierUnavailableError(ExecutionError):
    """Recoverable error indicating an execution tier/backend cannot service the request."""


class TargetNotFoundError(ExecutionError):
    """Recoverable error indicating the requested UI/DOM/file target was not found on a tier."""


class PreConditionError(ExecutionError):
    """Raised when a tool's pre-condition check returns False."""


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ToolResult(_FrozenModel):
    """Immutable result envelope returned by ExecutionMesh and McpToolServer."""

    ok: bool
    tool_name: str
    tier: int | None = None
    data: Any = None
    taint: TaintLevel = TaintLevel.TRUSTED_OWNER
    tx_id: str | None = None
    draft_id: str | None = None
    rolled_back: bool = False
    error: str | None = None
    audit_seq: int | None = None


class DraftEntry(_FrozenModel):
    """Staged external_write payload awaiting explicit owner dispatch approval."""

    draft_id: str = Field(min_length=8, max_length=128)
    tool_name: str = Field(min_length=1, max_length=128)
    args_sha256: str
    payload: dict[str, Any]
    taint: TaintLevel
    reason: str
    status: Literal["pending", "approved", "discarded", "dispatched"]
    created_at_utc: str
    updated_at_utc: str


class TxBackupEntry(_FrozenModel):
    """Pre-image backup record for a single path inside a CoW transaction."""

    path: str
    existed: bool
    sha256: str | None = None
    backup_name: str | None = None


class TxManifest(_FrozenModel):
    """Persisted SHA-256 manifest stored at .winai_tx/<tx_id>/manifest.json."""

    tx_id: str
    root_dir: str
    entries: tuple[TxBackupEntry, ...]
    status: Literal["staged", "committed", "rolled_back"]
    created_at_utc: str


class TierAttemptRecord(_FrozenModel):
    """Diagnostic record emitted for each tier attempted during escalation."""

    tier: int
    tool_name: str
    status: Literal["ok", "fallback", "failed"]
    reason: str


class EscalationResult(_FrozenModel):
    """Outcome of ascending-tier execution with full attempt history."""

    result: ToolResult
    attempts: tuple[TierAttemptRecord, ...]


@dataclass(frozen=True)
class ToolDefinition:
    """Registered tool combining an immutable ToolContract with lifecycle hooks."""

    contract: ToolContract
    execute: ToolFn
    pre_check: CheckFn | None = None
    post_check: PostCheckFn | None = None
    rollback: RollbackFn | None = None
    target_paths: TargetPathsFn | None = None
    tier: int = 0
    input_schema: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "additionalProperties": True}
    )


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_bytes(target: Path, data: bytes) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{secrets.token_hex(6)}.tmp"
    try:
        with tmp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
    return sha256_hex(data)


class TransactionalTxManager:
    """Copy-on-Write SHA-256 pre-image transaction manager with atomic os.replace commits."""

    def __init__(self, base_dir: Path | str, tx_dirname: str = ".winai_tx") -> None:
        self._base_dir = Path(base_dir).resolve()
        self._tx_root = self._base_dir / tx_dirname
        self._tx_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._manifests: dict[str, TxManifest] = {}

    @property
    def tx_root(self) -> Path:
        """Directory containing per-transaction pre-image backups and manifests."""
        return self._tx_root

    def _tx_dir(self, tx_id: str) -> Path:
        return self._tx_root / tx_id

    def _write_manifest(self, manifest: TxManifest) -> None:
        tx_dir = self._tx_dir(manifest.tx_id)
        raw = canonical_json_bytes(manifest.model_dump(mode="json"))
        _atomic_write_bytes(tx_dir / "manifest.json", raw)

    def _snapshot_path(self, tx_dir: Path, idx: int, raw_path: Path | str) -> TxBackupEntry:
        resolved = Path(raw_path).resolve()
        if resolved.is_file():
            backup_name = f"{idx:04d}.bak"
            shutil.copy2(resolved, tx_dir / backup_name)
            return TxBackupEntry(
                path=str(resolved),
                existed=True,
                sha256=_file_sha256(resolved),
                backup_name=backup_name,
            )
        return TxBackupEntry(path=str(resolved), existed=False)

    def begin(self, target_paths: Sequence[Path | str]) -> TxManifest:
        """Snapshot pre-image SHA-256 backups for all target paths into .winai_tx/<tx_id>/."""
        tx_id = f"tx-{secrets.token_hex(8)}"
        tx_dir = self._tx_dir(tx_id)
        tx_dir.mkdir(parents=True, exist_ok=False)
        entries = tuple(
            self._snapshot_path(tx_dir, idx, path) for idx, path in enumerate(target_paths)
        )
        manifest = TxManifest(
            tx_id=tx_id,
            root_dir=str(self._base_dir),
            entries=entries,
            status="staged",
            created_at_utc=_utc_now_iso(),
        )
        with self._lock:
            self._write_manifest(manifest)
            self._manifests[tx_id] = manifest
        return manifest

    def atomic_write_file(
        self,
        path: Path | str,
        content: bytes | str,
        *,
        encoding: str = "utf-8",
    ) -> str:
        """Write bytes/text atomically via sibling temp file + fsync + os.replace."""
        data = content if isinstance(content, bytes) else content.encode(encoding)
        return _atomic_write_bytes(Path(path).resolve(), data)

    def commit(self, tx_id: str) -> TxManifest:
        """Mark a staged transaction committed atomically."""
        with self._lock:
            manifest = self.get_manifest(tx_id)
            if manifest.status != "staged":
                raise ExecutionError(f"cannot commit tx {tx_id} in status {manifest.status}")
            updated = manifest.model_copy(update={"status": "committed"})
            self._write_manifest(updated)
            self._manifests[tx_id] = updated
            return updated

    def _restore_entry(self, tx_dir: Path, entry: TxBackupEntry) -> None:
        target = Path(entry.path)
        if not entry.existed:
            target.unlink(missing_ok=True)
            return
        if entry.backup_name is None:
            raise ExecutionError(f"missing backup_name for existing path {entry.path}")
        backup_file = tx_dir / entry.backup_name
        data = backup_file.read_bytes()
        if entry.sha256 is not None and sha256_hex(data) != entry.sha256:
            raise ExecutionError(f"pre-image backup integrity mismatch for {entry.path}")
        _atomic_write_bytes(target, data)

    def rollback(self, tx_id: str) -> TxManifest:
        """Restore SHA-256 pre-images and remove newly created files for tx_id."""
        with self._lock:
            manifest = self.get_manifest(tx_id)
            if manifest.status == "rolled_back":
                return manifest
            tx_dir = self._tx_dir(tx_id)
            for entry in manifest.entries:
                self._restore_entry(tx_dir, entry)
            updated = manifest.model_copy(update={"status": "rolled_back"})
            self._write_manifest(updated)
            self._manifests[tx_id] = updated
            return updated

    def get_manifest(self, tx_id: str) -> TxManifest:
        """Load a transaction manifest from cache or disk."""
        with self._lock:
            cached = self._manifests.get(tx_id)
            if cached is not None:
                return cached
        manifest_path = self._tx_dir(tx_id) / "manifest.json"
        if not manifest_path.is_file():
            raise ExecutionError(f"unknown transaction id: {tx_id}")
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = TxManifest.model_validate(raw)
        with self._lock:
            self._manifests[tx_id] = manifest
        return manifest


class DraftQueue:
    """Thread-safe Draft Queue staging external_write payloads prior to explicit dispatch."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._drafts: dict[str, DraftEntry] = {}

    def stage(
        self,
        tool_name: str,
        payload: Mapping[str, Any],
        *,
        taint: TaintLevel,
        reason: str = "external_write_staged",
    ) -> DraftEntry:
        """Stage an external_write payload as a pending DraftEntry."""
        now = _utc_now_iso()
        draft = DraftEntry(
            draft_id=f"draft-{secrets.token_hex(8)}",
            tool_name=tool_name,
            args_sha256=compute_args_sha256(payload),
            payload=dict(payload),
            taint=taint,
            reason=reason,
            status="pending",
            created_at_utc=now,
            updated_at_utc=now,
        )
        with self._lock:
            self._drafts[draft.draft_id] = draft
        return draft

    def get(self, draft_id: str) -> DraftEntry | None:
        """Retrieve a draft entry by draft_id if present."""
        with self._lock:
            return self._drafts.get(draft_id)

    def list_pending(self) -> list[DraftEntry]:
        """Return all pending staged drafts."""
        with self._lock:
            return [d for d in self._drafts.values() if d.status == "pending"]

    def _transition(
        self,
        draft_id: str,
        expected: str,
        target: Literal["approved", "discarded", "dispatched"],
    ) -> DraftEntry:
        with self._lock:
            draft = self._drafts.get(draft_id)
            if draft is None:
                raise ExecutionError(f"unknown draft id: {draft_id}")
            if draft.status != expected:
                raise ExecutionError(
                    f"draft {draft_id} transition {draft.status}->{target} invalid"
                )
            updated = draft.model_copy(update={"status": target, "updated_at_utc": _utc_now_iso()})
            self._drafts[draft_id] = updated
            return updated

    def approve(self, draft_id: str) -> DraftEntry:
        """Approve a pending draft for dispatch."""
        return self._transition(draft_id, "pending", "approved")

    def discard(self, draft_id: str) -> DraftEntry:
        """Discard a pending draft."""
        return self._transition(draft_id, "pending", "discarded")

    def mark_dispatched(self, draft_id: str) -> DraftEntry:
        """Transition an approved draft to dispatched."""
        return self._transition(draft_id, "approved", "dispatched")


@dataclass(frozen=True)
class _CallCtx:
    caller_role: str = "planner"
    taint: TaintLevel = TaintLevel.TRUSTED_OWNER
    approval_id: str | None = None
    stepup_verified: bool = False
    direct_send: bool = False


class ExecutionMesh:
    """Security-enforced execution mesh combining policy, leases, CoW tx, drafts, and audit."""

    def __init__(
        self,
        policy_engine: PolicyEngine,
        lease_manager: LeaseManager,
        *,
        audit_store: AuditStore | None = None,
        tx_manager: TransactionalTxManager | None = None,
        draft_queue: DraftQueue | None = None,
        kill_epoch_provider: Callable[[], int] | None = None,
    ) -> None:
        self._policy = policy_engine
        self._leases = lease_manager
        self._audit = audit_store
        self._tx = tx_manager
        self._drafts = draft_queue if draft_queue is not None else DraftQueue()
        self._kill_epoch_provider = kill_epoch_provider or (lambda: 0)
        self._tools: dict[str, ToolDefinition] = {}
        self._lock = threading.RLock()

    @property
    def draft_queue(self) -> DraftQueue:
        """Draft queue used to stage external_write calls."""
        return self._drafts

    @property
    def tx_manager(self) -> TransactionalTxManager | None:
        """Optional CoW transactional backup manager for local_write calls."""
        return self._tx

    def register(self, tool_def: ToolDefinition) -> None:
        """Register a ToolDefinition enforcing unique tool names."""
        with self._lock:
            name = tool_def.contract.name
            if name in self._tools:
                raise ExecutionError(f"tool already registered: {name}")
            self._tools[name] = tool_def

    def list_tools(self) -> list[ToolDefinition]:
        """Return registered ToolDefinitions sorted by tier and name."""
        with self._lock:
            return sorted(self._tools.values(), key=lambda t: (t.tier, t.contract.name))

    def get_tool(self, name: str) -> ToolDefinition | None:
        """Return registered ToolDefinition or None if absent."""
        with self._lock:
            return self._tools.get(name)

    def _audit_event(
        self,
        *,
        actor: str,
        tool_name: str,
        decision: str,
        taint: TaintLevel,
        side_effect: SideEffectClass | None,
        details: dict[str, Any],
    ) -> int | None:
        if self._audit is None:
            return None
        record = self._audit.append(
            actor=actor,
            action=f"exec.{tool_name}",
            decision=decision,
            kill_epoch=self._kill_epoch_provider(),
            taint_level=taint,
            side_effect_class=side_effect,
            details=details,
        )
        return record.seq

    def _verify_lease(
        self,
        tool_def: ToolDefinition,
        args: Mapping[str, Any],
        lease: SignedLease | None,
        ctx: _CallCtx,
    ) -> None:
        c = tool_def.contract
        if not c.requires_lease:
            return
        if lease is None:
            self._audit_event(
                actor=ctx.caller_role, tool_name=c.name, decision="deny_missing_lease",
                taint=ctx.taint, side_effect=c.side_effect_class, details={"tier": tool_def.tier},
            )
            raise SecurityDeniedError(f"missing capability lease for {c.name}")
        ok, reason = self._leases.verify_and_consume(
            lease, tool_name=c.name, args=args, side_effect_class=c.side_effect_class
        )
        if not ok:
            self._audit_event(
                actor=ctx.caller_role, tool_name=c.name, decision="deny_lease",
                taint=ctx.taint, side_effect=c.side_effect_class,
                details={"reason": reason, "tier": tool_def.tier},
            )
            raise SecurityDeniedError(f"lease rejected for {c.name}: {reason}")

    def _enforce_policy_and_lease(
        self,
        tool_def: ToolDefinition,
        args: Mapping[str, Any],
        lease: SignedLease | None,
        ctx: _CallCtx,
    ) -> str:
        c = tool_def.contract
        ev = self._policy.evaluate(
            c, args, ctx.taint, ctx.caller_role,
            approval_id=ctx.approval_id, stepup_verified=ctx.stepup_verified,
        )
        if ev.decision is not PolicyDecision.ALLOW:
            self._audit_event(
                actor=ctx.caller_role, tool_name=c.name, decision="deny_policy",
                taint=ctx.taint, side_effect=c.side_effect_class,
                details={"policy_decision": ev.decision.value, "reason": ev.reason},
            )
            raise SecurityDeniedError(f"policy denied {c.name} ({ev.decision.value}): {ev.reason}")
        self._verify_lease(tool_def, args, lease, ctx)
        return ev.args_sha256

    def _maybe_stage_draft(
        self, tool_def: ToolDefinition, args: Mapping[str, Any], ctx: _CallCtx, args_sha256: str
    ) -> ToolResult | None:
        c = tool_def.contract
        if c.side_effect_class is not SideEffectClass.EXTERNAL_WRITE:
            return None
        if ctx.direct_send and ctx.stepup_verified:
            return None
        draft = self._drafts.stage(
            c.name, args, taint=ctx.taint, reason="external_write_draft_queue"
        )
        seq = self._audit_event(
            actor=ctx.caller_role, tool_name=c.name, decision="draft_staged",
            taint=ctx.taint, side_effect=c.side_effect_class,
            details={"draft_id": draft.draft_id, "args_sha256": args_sha256},
        )
        return ToolResult(
            ok=True, tool_name=c.name, tier=tool_def.tier,
            data={"status": "draft_queued", "draft_id": draft.draft_id},
            taint=ctx.taint, draft_id=draft.draft_id, audit_seq=seq,
        )

    def _begin_tx_if_needed(self, tool_def: ToolDefinition, args: Mapping[str, Any]) -> str | None:
        if (
            self._tx is None
            or tool_def.contract.side_effect_class is not SideEffectClass.LOCAL_WRITE
            or tool_def.target_paths is None
        ):
            return None
        paths = list(tool_def.target_paths(args))
        return None if not paths else self._tx.begin(paths).tx_id

    def _rollback_safe(
        self, tool_def: ToolDefinition, args: Mapping[str, Any], tx_id: str | None, out: Any | None
    ) -> bool:
        rolled_back = False
        if tx_id is not None and self._tx is not None:
            self._tx.rollback(tx_id)
            rolled_back = True
        if tool_def.rollback is not None:
            tool_def.rollback(args, out)
            rolled_back = True
        return rolled_back

    def _finalize_output(
        self,
        tool_def: ToolDefinition,
        args: Mapping[str, Any],
        ctx: _CallCtx,
        tx_id: str | None,
        args_sha256: str,
        raw_output: Any,
    ) -> ToolResult:
        c = tool_def.contract
        out_taint = (
            join_taint(ctx.taint, raw_output.taint)
            if isinstance(raw_output, TaintedValue)
            else ctx.taint
        )
        out_data = raw_output.value if isinstance(raw_output, TaintedValue) else raw_output
        if tool_def.post_check is not None and not tool_def.post_check(args, raw_output):
            rolled = self._rollback_safe(tool_def, args, tx_id, raw_output)
            seq = self._audit_event(
                actor=ctx.caller_role, tool_name=c.name, decision="rolled_back_postcheck",
                taint=out_taint, side_effect=c.side_effect_class,
                details={"tx_id": tx_id, "rolled_back": rolled, "args_sha256": args_sha256},
            )
            return ToolResult(
                ok=False, tool_name=c.name, tier=tool_def.tier, data=out_data,
                taint=out_taint, tx_id=tx_id, rolled_back=rolled,
                error="post_condition_failed", audit_seq=seq,
            )
        if tx_id is not None and self._tx is not None:
            self._tx.commit(tx_id)
        seq = self._audit_event(
            actor=ctx.caller_role, tool_name=c.name, decision="executed",
            taint=out_taint, side_effect=c.side_effect_class,
            details={"tier": tool_def.tier, "tx_id": tx_id, "args_sha256": args_sha256},
        )
        return ToolResult(
            ok=True, tool_name=c.name, tier=tool_def.tier,
            data=out_data, taint=out_taint, tx_id=tx_id, audit_seq=seq,
        )

    def _invoke_with_tx(
        self, tool_def: ToolDefinition, args: Mapping[str, Any], ctx: _CallCtx, args_sha256: str
    ) -> ToolResult:
        c = tool_def.contract
        tx_id = self._begin_tx_if_needed(tool_def, args)
        try:
            raw_output = tool_def.execute(args)
        except (TierUnavailableError, TargetNotFoundError, SecurityDeniedError, LeaseError) as exc:
            self._rollback_safe(tool_def, args, tx_id, None)
            self._audit_event(
                actor=ctx.caller_role, tool_name=c.name, decision="error_rethrow",
                taint=ctx.taint, side_effect=c.side_effect_class,
                details={"error": type(exc).__name__, "reason": str(exc), "tx_id": tx_id},
            )
            raise
        except Exception as exc:
            rolled = self._rollback_safe(tool_def, args, tx_id, None)
            seq = self._audit_event(
                actor=ctx.caller_role, tool_name=c.name, decision="rolled_back_error",
                taint=ctx.taint, side_effect=c.side_effect_class,
                details={"error": str(exc), "tx_id": tx_id, "rolled_back": rolled},
            )
            return ToolResult(
                ok=False, tool_name=c.name, tier=tool_def.tier, taint=ctx.taint,
                tx_id=tx_id, rolled_back=rolled, error=str(exc), audit_seq=seq,
            )
        return self._finalize_output(tool_def, args, ctx, tx_id, args_sha256, raw_output)

    def execute(
        self,
        tool_name: str,
        args: Mapping[str, Any],
        *,
        lease: SignedLease | None = None,
        caller_role: str = "planner",
        taint: TaintLevel = TaintLevel.TRUSTED_OWNER,
        approval_id: str | None = None,
        stepup_verified: bool = False,
        direct_send: bool = False,
    ) -> ToolResult:
        """Enforce policy, lease, pre/post checks, CoW rollback, draft queue, and audit."""
        ctx = _CallCtx(caller_role, taint, approval_id, stepup_verified, direct_send)
        tool_def = self.get_tool(tool_name)
        if tool_def is None:
            ev = self._policy.evaluate(tool_name, args, taint, caller_role)
            self._audit_event(
                actor=caller_role, tool_name=tool_name, decision="deny_unknown_tool",
                taint=taint, side_effect=None, details={"reason": ev.reason},
            )
            raise SecurityDeniedError(f"unknown tool denied: {tool_name}")
        args_sha256 = self._enforce_policy_and_lease(tool_def, args, lease, ctx)
        staged = self._maybe_stage_draft(tool_def, args, ctx, args_sha256)
        if staged is not None:
            return staged
        if tool_def.pre_check is not None and not tool_def.pre_check(args):
            self._audit_event(
                actor=caller_role, tool_name=tool_name, decision="deny_precondition",
                taint=taint, side_effect=tool_def.contract.side_effect_class,
                details={"args_sha256": args_sha256},
            )
            raise PreConditionError(f"pre_condition failed for {tool_name}")
        return self._invoke_with_tx(tool_def, args, ctx, args_sha256)

    def _run_tier_attempt(
        self,
        tier: int,
        tool_name: str,
        args: Mapping[str, Any],
        lease: SignedLease | None,
        lease_factory: LeaseFactoryFn | None,
        ctx: _CallCtx,
    ) -> tuple[ToolResult | None, TierAttemptRecord]:
        tool_def = self.get_tool(tool_name)
        tier_lease = (
            lease_factory(tier, tool_name, args, tool_def.contract.side_effect_class)
            if (lease_factory is not None and tool_def is not None)
            else lease
        )
        try:
            res = self.execute(
                tool_name, args, lease=tier_lease, caller_role=ctx.caller_role, taint=ctx.taint,
                approval_id=ctx.approval_id, stepup_verified=ctx.stepup_verified,
                direct_send=ctx.direct_send,
            )
        except (SecurityDeniedError, LeaseError):
            raise
        except (TierUnavailableError, TargetNotFoundError) as exc:
            return None, TierAttemptRecord(
                tier=tier, tool_name=tool_name, status="fallback", reason=str(exc)
            )
        status: Literal["ok", "failed"] = "ok" if res.ok else "failed"
        return res, TierAttemptRecord(
            tier=tier, tool_name=tool_name, status=status, reason=res.error or "ok"
        )

    def execute_with_escalation(
        self,
        tiers: Sequence[tuple[int, str]],
        args: Mapping[str, Any],
        *,
        lease: SignedLease | None = None,
        lease_factory: LeaseFactoryFn | None = None,
        caller_role: str = "planner",
        taint: TaintLevel = TaintLevel.TRUSTED_OWNER,
        approval_id: str | None = None,
        stepup_verified: bool = False,
        direct_send: bool = False,
    ) -> EscalationResult:
        """Try tiers ascending (T1->T5); fall back only on recoverable tier/target errors."""
        if not tiers:
            raise TierUnavailableError("no execution tiers supplied")
        ctx = _CallCtx(caller_role, taint, approval_id, stepup_verified, direct_send)
        attempts: list[TierAttemptRecord] = []
        for tier, tool_name in sorted(tiers, key=lambda item: item[0]):
            res, record = self._run_tier_attempt(tier, tool_name, args, lease, lease_factory, ctx)
            attempts.append(record)
            if res is not None:
                return EscalationResult(result=res, attempts=tuple(attempts))
        raise TierUnavailableError(f"all execution tiers exhausted: {attempts[-1].reason}")


class McpToolServer:
    """MCP-standard list_tools/call_tool protocol surface over ExecutionMesh."""

    def __init__(self, mesh: ExecutionMesh) -> None:
        self._mesh = mesh

    def register(self, tool_def: ToolDefinition) -> None:
        """Register a tool on the underlying ExecutionMesh."""
        self._mesh.register(tool_def)

    def list_tools(self) -> list[dict[str, Any]]:
        """Expose MCP-compatible tool descriptors including contract annotations."""
        descriptors: list[dict[str, Any]] = []
        for tool_def in self._mesh.list_tools():
            c = tool_def.contract
            descriptors.append(
                {
                    "name": c.name,
                    "description": c.description or f"{c.name} (tier {tool_def.tier})",
                    "inputSchema": tool_def.input_schema,
                    "annotations": {
                        "version": c.version,
                        "tier": tool_def.tier,
                        "side_effect_class": c.side_effect_class.value,
                        "pre_condition": c.pre_condition,
                        "post_condition": c.post_condition,
                        "rollback_hint": c.rollback_hint,
                        "requires_lease": c.requires_lease,
                    },
                }
            )
        return descriptors

    def call_tool(
        self,
        name: str,
        args: Mapping[str, Any],
        *,
        lease: SignedLease | None = None,
        caller_role: str = "planner",
        taint: TaintLevel = TaintLevel.TRUSTED_OWNER,
        approval_id: str | None = None,
        stepup_verified: bool = False,
        direct_send: bool = False,
    ) -> ToolResult:
        """Invoke a registered tool via the security-enforced ExecutionMesh."""
        return self._mesh.execute(
            name,
            args,
            lease=lease,
            caller_role=caller_role,
            taint=taint,
            approval_id=approval_id,
            stepup_verified=stepup_verified,
            direct_send=direct_send,
        )
