"""Fail-closed policy engine, destructive pattern scanner, and single-use approval queue."""

from __future__ import annotations

import base64
import hmac
import re
import secrets
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from common.config import PolicyConfig
from common.schemas import (
    SideEffectClass,
    TaintLevel,
    ToolContract,
    canonical_json_bytes,
    sha256_hex,
)
from common.telemetry import AuditStore

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u202a-\u202e\u2066-\u2069]")
_BASE64_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{12,}={0,2}(?![A-Za-z0-9+/=])")
_DEFAULT_ALLOWED_ROLES: frozenset[str] = frozenset({"owner", "planner", "daemon", "worker"})
_MAX_SCAN_DEPTH = 16

_DESTRUCTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("format_drive", re.compile(r"(?i)(?:\bformat(?:\.com)?\s+[a-z]:|\bformat_disk\b)")),
    ("diskpart", re.compile(r"(?i)\bdiskpart\b")),
    ("cipher_wipe", re.compile(r"(?i)\bcipher(?:\.exe)?\s+/w\b")),
    ("bcdedit", re.compile(r"(?i)\bbcdedit\b")),
    ("recursive_rd", re.compile(r"(?i)\b(?:rd|rmdir)\s+(?:[^\n]{0,40}/s\b|/s\b)")),
    (
        "recursive_del",
        re.compile(r"(?i)\bdel\s+(?:[^\n]{0,40}/f[^\n]{0,40}/s\b|[^\n]{0,40}/s[^\n]{0,40}/f\b)"),
    ),
    ("ps_remove_item_recurse", re.compile(r"(?i)\bremove-item\b[^\n]{0,120}(?:-recurse|\s-r\b)")),
    (
        "rm_rf_root",
        re.compile(r"(?i)\brm\s+-(?:[a-z]*r[a-z]*f|[a-z]*f[a-z]*r)[a-z]*\s+/(?:\s|$|\*)"),
    ),
    ("reg_delete", re.compile(r"(?i)(?:\breg(?:\.exe)?\s+delete\b|\bregistry_delete\b)")),
    ("sql_drop", re.compile(r"(?i)(?:\bdrop\s+(?:table|database|schema)\b|\bdrop_database\b)")),
    ("sql_truncate", re.compile(r"(?i)\btruncate\s+table\b")),
    (
        "system_destruction",
        re.compile(
            r"(?i)(?:\bmkfs(?:\.[a-z0-9]+)?\b|\bdd\s+if=/dev/zero\b|"
            r"\bvssadmin\s+delete\s+shadows\b|\bwbadmin\s+delete\b|\bsc\s+delete\b|"
            r"\bwipe_disk\b|\bfactory_reset\b)"
        ),
    ),
    (
        "encoded_powershell",
        re.compile(r"(?i)\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]{0,120}-(?:enc|encodedcommand)\b"),
    ),
    ("powershell_iex", re.compile(r"(?i)(?:\binvoke-expression\b|\biex\s*\()")),
)


class PolicyDecision(StrEnum):
    """Fail-closed evaluation verdicts produced by PolicyEngine."""

    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    REQUIRE_STEPUP = "require_stepup"
    DENY = "deny"


class ApprovalStatus(StrEnum):
    """Lifecycle states of an ApprovalCard inside ApprovalQueue."""

    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    CONSUMED = "consumed"


class ApprovalError(RuntimeError):
    """Raised on invalid ApprovalQueue state transitions."""


class ApprovalCard(BaseModel):
    """Immutable owner-facing approval card bound to exact canonical args SHA-256."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    card_id: str = Field(min_length=8, max_length=128)
    tool_name: str = Field(min_length=1, max_length=128)
    side_effect_class: SideEffectClass
    args_sha256: str
    diff_preview: str = Field(max_length=2000)
    reason: str = Field(min_length=1, max_length=500)
    taint: TaintLevel
    created_at: datetime
    expires_at: datetime

    @field_validator("args_sha256")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        if not _SHA256_HEX_RE.match(value):
            raise ValueError("args_sha256 must be 64 lowercase hexadecimal characters")
        return value


class PolicyEvaluation(BaseModel):
    """Immutable policy engine evaluation result."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: PolicyDecision
    reason: str
    args_sha256: str
    tool_name: str
    side_effect_class: SideEffectClass | None = None
    taint: TaintLevel
    matched_rules: tuple[str, ...] = ()
    audit_seq: int | None = None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def compute_args_sha256(args: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 hex digest for tool arguments."""
    return sha256_hex(canonical_json_bytes(dict(args)))


def _normalize_for_scan(text: str) -> str:
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    return " ".join(cleaned.split())


def _decode_base64_for_scan(text: str) -> list[str]:
    decoded_items: list[str] = []
    for match in _BASE64_TOKEN_RE.finditer(text):
        token = match.group(0)
        padded = token + "=" * ((4 - len(token) % 4) % 4)
        try:
            raw = base64.b64decode(padded, validate=True)
            decoded = raw.decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if len(decoded) >= 4 and all(ch.isprintable() or ch.isspace() for ch in decoded):
            decoded_items.append(_normalize_for_scan(decoded))
    return decoded_items


def _collect_strings(obj: Any, out: list[str], depth: int = 0) -> None:
    if depth > _MAX_SCAN_DEPTH:
        raise ValueError("argument nesting exceeded scan depth limit")
    if isinstance(obj, str):
        normalized = _normalize_for_scan(obj)
        out.append(normalized)
        out.extend(_decode_base64_for_scan(normalized))
    elif isinstance(obj, Mapping):
        for key, value in obj.items():
            _collect_strings(str(key), out, depth + 1)
            _collect_strings(value, out, depth + 1)
    elif isinstance(obj, (list, tuple, set)):
        for item in obj:
            _collect_strings(item, out, depth + 1)


def scan_destructive_patterns(tool_name: str, args: Mapping[str, Any]) -> tuple[str, ...]:
    """Recursively scan tool name and arguments for catastrophic destructive commands."""
    candidates: list[str] = [_normalize_for_scan(tool_name)]
    _collect_strings(args, candidates)
    candidates.append(_normalize_for_scan(canonical_json_bytes(dict(args)).decode("utf-8")))

    hits: set[str] = set()
    for text in candidates:
        for rule_name, pattern in _DESTRUCTIVE_PATTERNS:
            if pattern.search(text):
                hits.add(rule_name)
    return tuple(sorted(hits))


class ApprovalQueue:
    """Thread-safe queue enforcing exact args_sha256 match, expiry, and single-use consume."""

    def __init__(self, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._cards: dict[str, ApprovalCard] = {}
        self._statuses: dict[str, ApprovalStatus] = {}

    def enqueue(
        self,
        *,
        tool_name: str,
        side_effect_class: SideEffectClass,
        args: Mapping[str, Any],
        diff_preview: str,
        reason: str,
        taint: TaintLevel,
        ttl_seconds: int = 60,
    ) -> ApprovalCard:
        """Create and enqueue a pending ApprovalCard bound to canonical args SHA-256."""
        if ttl_seconds < 1 or ttl_seconds > 3600:
            raise ApprovalError("ttl_seconds must be between 1 and 3600")
        now = self._clock()
        card = ApprovalCard(
            card_id=secrets.token_hex(12),
            tool_name=tool_name,
            side_effect_class=side_effect_class,
            args_sha256=compute_args_sha256(args),
            diff_preview=diff_preview[:2000],
            reason=reason[:500],
            taint=taint,
            created_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        with self._lock:
            self._cards[card.card_id] = card
            self._statuses[card.card_id] = ApprovalStatus.PENDING
        return card

    def _effective_status_locked(self, card_id: str) -> ApprovalStatus | None:
        status = self._statuses.get(card_id)
        card = self._cards.get(card_id)
        if status is None or card is None:
            return None
        if status in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED) and (
            self._clock() >= card.expires_at
        ):
            self._statuses[card_id] = ApprovalStatus.EXPIRED
            return ApprovalStatus.EXPIRED
        return status

    def get_card(self, card_id: str) -> ApprovalCard | None:
        """Return the ApprovalCard for card_id if known."""
        with self._lock:
            return self._cards.get(card_id)

    def get_status(self, card_id: str) -> ApprovalStatus | None:
        """Return current effective status (transitioning expired cards)."""
        with self._lock:
            return self._effective_status_locked(card_id)

    def list_pending(self) -> list[ApprovalCard]:
        """Return all unexpired pending ApprovalCards."""
        with self._lock:
            return [
                card
                for card_id, card in self._cards.items()
                if self._effective_status_locked(card_id) is ApprovalStatus.PENDING
            ]

    def approve(self, card_id: str, approved_by: str = "owner") -> ApprovalCard:
        """Approve a pending unexpired ApprovalCard."""
        if not approved_by.strip():
            raise ApprovalError("approved_by must not be blank")
        with self._lock:
            status = self._effective_status_locked(card_id)
            if status is None:
                raise ApprovalError("unknown approval card")
            if status is not ApprovalStatus.PENDING:
                raise ApprovalError(f"cannot approve card in status {status.value}")
            self._statuses[card_id] = ApprovalStatus.APPROVED
            return self._cards[card_id]

    def deny(self, card_id: str, denied_by: str = "owner") -> ApprovalCard:
        """Deny a pending ApprovalCard."""
        if not denied_by.strip():
            raise ApprovalError("denied_by must not be blank")
        with self._lock:
            status = self._effective_status_locked(card_id)
            if status is None:
                raise ApprovalError("unknown approval card")
            if status is not ApprovalStatus.PENDING:
                raise ApprovalError(f"cannot deny card in status {status.value}")
            self._statuses[card_id] = ApprovalStatus.DENIED
            return self._cards[card_id]

    def consume(
        self,
        card_id: str,
        *,
        tool_name: str,
        args_sha256: str,
        side_effect_class: SideEffectClass,
    ) -> tuple[bool, str]:
        """Atomically verify and single-use consume an approved ApprovalCard."""
        with self._lock:
            card = self._cards.get(card_id)
            status = self._effective_status_locked(card_id)
            if card is None or status is None:
                return False, "unknown_approval_id"
            if status is ApprovalStatus.EXPIRED:
                return False, "approval_expired"
            if status is ApprovalStatus.CONSUMED:
                return False, "approval_already_consumed"
            if status is not ApprovalStatus.APPROVED:
                return False, f"approval_not_approved:{status.value}"
            if not hmac.compare_digest(card.tool_name, tool_name):
                return False, "approval_tool_mismatch"
            if card.side_effect_class is not side_effect_class:
                return False, "approval_side_effect_mismatch"
            if not hmac.compare_digest(card.args_sha256, args_sha256):
                return False, "approval_args_sha256_mismatch"
            self._statuses[card_id] = ApprovalStatus.CONSUMED
            return True, "ok"


class PolicyEngine:
    """Fail-closed policy evaluator against PolicyConfig, taint lattice, and audit ledger."""

    def __init__(
        self,
        policy_config: PolicyConfig,
        audit_store: AuditStore | None = None,
        *,
        allowed_tools: Mapping[str, ToolContract] | None = None,
        approval_queue: ApprovalQueue | None = None,
        kill_epoch_provider: Callable[[], int] | None = None,
        allowed_roles: frozenset[str] = _DEFAULT_ALLOWED_ROLES,
    ) -> None:
        self._policy = policy_config
        self._audit = audit_store
        self._allowed_tools: dict[str, ToolContract] | None = (
            None if allowed_tools is None else dict(allowed_tools)
        )
        self._approval_queue = approval_queue
        self._kill_epoch_provider = kill_epoch_provider or (lambda: 0)
        self._allowed_roles = allowed_roles

    def _record_audit(
        self,
        *,
        actor: str,
        tool_name: str,
        decision: PolicyDecision,
        taint: TaintLevel,
        side_effect_class: SideEffectClass | None,
        reason: str,
        args_sha256: str,
        matched_rules: tuple[str, ...],
    ) -> tuple[PolicyDecision, str, int | None]:
        if self._audit is None:
            return decision, reason, None
        try:
            record = self._audit.append(
                actor=actor or "unknown",
                action=f"policy.eval:{tool_name}",
                decision=decision.value,
                kill_epoch=self._kill_epoch_provider(),
                taint_level=taint,
                side_effect_class=side_effect_class,
                details={
                    "reason": reason,
                    "args_sha256": args_sha256,
                    "matched_rules": list(matched_rules),
                },
            )
            return decision, reason, record.seq
        except Exception:
            return PolicyDecision.DENY, "audit_write_failed", None

    def _finalize(
        self,
        *,
        actor: str,
        tool_name: str,
        decision: PolicyDecision,
        taint: TaintLevel,
        side_effect_class: SideEffectClass | None,
        reason: str,
        args_sha256: str,
        matched_rules: tuple[str, ...] = (),
    ) -> PolicyEvaluation:
        final_decision, final_reason, audit_seq = self._record_audit(
            actor=actor,
            tool_name=tool_name,
            decision=decision,
            taint=taint,
            side_effect_class=side_effect_class,
            reason=reason,
            args_sha256=args_sha256,
            matched_rules=matched_rules,
        )
        return PolicyEvaluation(
            decision=final_decision,
            reason=final_reason,
            args_sha256=args_sha256,
            tool_name=tool_name,
            side_effect_class=side_effect_class,
            taint=taint,
            matched_rules=matched_rules,
            audit_seq=audit_seq,
        )

    def _resolve_contract(self, tool: ToolContract | str) -> tuple[ToolContract | None, str]:
        if isinstance(tool, ToolContract):
            if self._allowed_tools is not None:
                registered = self._allowed_tools.get(tool.name)
                if registered is None:
                    return None, "unknown_tool"
                if registered.side_effect_class is not tool.side_effect_class:
                    return None, "tool_side_effect_mismatch"
                return registered, "ok"
            return tool, "ok"
        if isinstance(tool, str) and self._allowed_tools is not None:
            registered = self._allowed_tools.get(tool)
            if registered is not None:
                return registered, "ok"
        return None, "unknown_tool"

    def _check_approval_id(
        self,
        approval_id: str,
        *,
        tool_name: str,
        args_sha256: str,
        side_effect_class: SideEffectClass,
    ) -> tuple[bool, str]:
        if self._approval_queue is None:
            return False, "approval_queue_unavailable"
        return self._approval_queue.consume(
            approval_id,
            tool_name=tool_name,
            args_sha256=args_sha256,
            side_effect_class=side_effect_class,
        )

    def _resolve_matrix_verdict(
        self,
        *,
        matrix_action: str,
        side_effect: SideEffectClass,
        taint: TaintLevel,
        stepup_verified: bool,
        approval_id: str | None,
        draft_queue_required: bool,
    ) -> tuple[PolicyDecision, str, tuple[str, ...]]:
        if matrix_action == "allow":
            return PolicyDecision.ALLOW, "allowed_by_policy", ("sink_matrix:allow",)
        if matrix_action == "allow_with_lease":
            return PolicyDecision.ALLOW, "allowed_with_lease", ("sink_matrix:allow_with_lease",)
        if matrix_action == "step_up_confirm":
            if not stepup_verified:
                return PolicyDecision.REQUIRE_STEPUP, "stepup_required", ("sink_matrix:step_up",)
            if draft_queue_required and approval_id is None and self._approval_queue is not None:
                return (
                    PolicyDecision.REQUIRE_APPROVAL,
                    "draft_queue_approval_required",
                    ("draft_queue",),
                )
            return PolicyDecision.ALLOW, "allowed_with_stepup", ("stepup_verified",)
        if matrix_action == "deny":
            if (
                stepup_verified
                and taint >= TaintLevel.UNTRUSTED_FILE
                and side_effect in (SideEffectClass.EXTERNAL_WRITE, SideEffectClass.PRIVILEGED)
            ):
                return (
                    PolicyDecision.ALLOW,
                    "allowed_tainted_stepup_override",
                    ("tainted_stepup_override",),
                )
            return PolicyDecision.DENY, "tainted_sink_denied", ("sink_matrix:deny",)
        return PolicyDecision.DENY, "unknown_matrix_action", ("fail_closed",)

    def _evaluate_matrix_action(
        self,
        *,
        matrix_action: str,
        side_effect: SideEffectClass,
        taint: TaintLevel,
        stepup_verified: bool,
        approval_id: str | None,
        contract: ToolContract,
        args_sha256: str,
    ) -> tuple[PolicyDecision, str, tuple[str, ...]]:
        side_policy = self._policy.side_effect_classes.get(side_effect.value)
        if side_policy is None:
            return PolicyDecision.DENY, "missing_side_effect_rule", ("fail_closed",)
        if approval_id is not None:
            ok, msg = self._check_approval_id(
                approval_id,
                tool_name=contract.name,
                args_sha256=args_sha256,
                side_effect_class=side_effect,
            )
            if not ok:
                return PolicyDecision.DENY, msg, ("approval_check",)
        return self._resolve_matrix_verdict(
            matrix_action=matrix_action,
            side_effect=side_effect,
            taint=taint,
            stepup_verified=stepup_verified,
            approval_id=approval_id,
            draft_queue_required=side_policy.draft_queue_required,
        )

    def _evaluate_core(
        self,
        tool: ToolContract | str,
        args: Mapping[str, Any],
        taint: TaintLevel,
        caller_role: str,
        approval_id: str | None,
        stepup_verified: bool,
    ) -> tuple[PolicyDecision, str, SideEffectClass | None, str, tuple[str, ...], str]:
        args_sha = compute_args_sha256(args)
        raw_name = tool.name if isinstance(tool, ToolContract) else str(tool)
        if caller_role not in self._allowed_roles or caller_role == "quarantined_reader":
            return (
                PolicyDecision.DENY,
                "caller_role_denied",
                None,
                args_sha,
                ("role_check",),
                raw_name,
            )
        contract, resolve_reason = self._resolve_contract(tool)
        if contract is None:
            return PolicyDecision.DENY, resolve_reason, None, args_sha, ("unknown_tool",), raw_name
        hits = scan_destructive_patterns(contract.name, args)
        if hits:
            return (
                PolicyDecision.DENY,
                "destructive_pattern_blocked",
                contract.side_effect_class,
                args_sha,
                hits,
                contract.name,
            )
        row = self._policy.taint_lattice.sink_matrix.get(taint.name)
        if row is None or contract.side_effect_class.value not in row:
            return (
                PolicyDecision.DENY,
                "missing_sink_matrix_rule",
                contract.side_effect_class,
                args_sha,
                ("fail_closed",),
                contract.name,
            )
        decision, reason, rules = self._evaluate_matrix_action(
            matrix_action=row[contract.side_effect_class.value],
            side_effect=contract.side_effect_class,
            taint=taint,
            stepup_verified=stepup_verified,
            approval_id=approval_id,
            contract=contract,
            args_sha256=args_sha,
        )
        return decision, reason, contract.side_effect_class, args_sha, rules, contract.name

    def evaluate(
        self,
        tool: ToolContract | str,
        args: Mapping[str, Any],
        taint: TaintLevel,
        caller_role: str,
        *,
        approval_id: str | None = None,
        stepup_verified: bool = False,
    ) -> PolicyEvaluation:
        """Evaluate a tool call fail-closed and log a hash-chained audit decision."""
        raw_name = tool.name if isinstance(tool, ToolContract) else str(tool)
        zero_hash = "0" * 64
        try:
            if not isinstance(args, Mapping):
                return self._finalize(
                    actor=caller_role,
                    tool_name=raw_name,
                    decision=PolicyDecision.DENY,
                    taint=taint,
                    side_effect_class=None,
                    reason="invalid_args_type",
                    args_sha256=zero_hash,
                )
            decision, reason, side_eff, args_sha, rules, tool_name = self._evaluate_core(
                tool, args, taint, caller_role, approval_id, stepup_verified
            )
            return self._finalize(
                actor=caller_role,
                tool_name=tool_name,
                decision=decision,
                taint=taint,
                side_effect_class=side_eff,
                reason=reason,
                args_sha256=args_sha,
                matched_rules=rules,
            )
        except Exception:
            return self._finalize(
                actor=caller_role,
                tool_name=raw_name,
                decision=PolicyDecision.DENY,
                taint=taint,
                side_effect_class=None,
                reason="policy_evaluation_error",
                args_sha256=zero_hash,
                matched_rules=("fail_closed",),
            )
