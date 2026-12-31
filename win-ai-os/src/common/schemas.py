"""Core frozen domain schemas and canonical serialization helpers for WinAI-OS."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from enum import IntEnum, StrEnum
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
T = TypeVar("T")


class TaintLevel(IntEnum):
    """Total-order taint lattice (monotonic join via max)."""

    TRUSTED_OWNER = 0
    INTERNAL_MEMORY = 1
    UNTRUSTED_FILE = 2
    UNTRUSTED_WEB = 3
    UNTRUSTED_COMMS = 4


class SideEffectClass(StrEnum):
    """Action side-effect classification governing leases and approval rules."""

    READ = "read"
    LOCAL_WRITE = "local_write"
    EXTERNAL_WRITE = "external_write"
    PRIVILEGED = "privileged"


def join_taint(first: TaintLevel, *others: TaintLevel) -> TaintLevel:
    """Return the monotonic least upper bound across one or more taint levels."""
    return max((first, *others))


def canonical_json_bytes(value: Any) -> bytes:
    """Serialize a JSON-compatible object to canonical sorted-key UTF-8 bytes."""
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return encoded.encode("utf-8")


def sha256_hex(data: bytes) -> str:
    """Compute a lowercase hexadecimal SHA-256 digest."""
    return hashlib.sha256(data).hexdigest()


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ToolContract(_FrozenModel):
    """Immutable contract required for every registered WinAI-OS tool."""

    name: str = Field(min_length=1, max_length=128)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    side_effect_class: SideEffectClass
    pre_condition: str = Field(min_length=1)
    post_condition: str = Field(min_length=1)
    rollback_hint: str = Field(min_length=1)
    description: str = ""
    max_timeout_seconds: int = Field(default=30, ge=1, le=3600)
    requires_lease: bool = True

    @field_validator("name", "pre_condition", "post_condition", "rollback_hint")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("field must not be blank")
        return stripped


class CapabilityLease(_FrozenModel):
    """Short-lived signed capability lease bound to args hash and kill_epoch."""

    jti: str = Field(min_length=8, max_length=128)
    tool_name: str = Field(min_length=1, max_length=128)
    side_effect_class: SideEffectClass
    args_sha256: str
    run_id: str = Field(min_length=1, max_length=128)
    kill_epoch: int = Field(ge=0)
    taint_ceiling: TaintLevel
    issued_at: datetime
    expires_at: datetime
    max_calls: int = Field(default=1, ge=1)
    signature: str = ""

    @field_validator("args_sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        if not _SHA256_HEX_RE.match(value):
            raise ValueError("args_sha256 must be 64 lowercase hexadecimal characters")
        return value

    @model_validator(mode="after")
    def _validate_expiry(self) -> CapabilityLease:
        if self.expires_at <= self.issued_at:
            raise ValueError("expires_at must be strictly after issued_at")
        return self


class IpcEnvelope(_FrozenModel):
    """Authenticated envelope carried inside !I length-prefixed IPC frames."""

    protocol_version: int = Field(default=1, ge=1, le=1)
    msg_id: str = Field(min_length=1, max_length=128)
    msg_type: str = Field(min_length=1, max_length=64)
    sender: str = Field(min_length=1, max_length=64)
    kill_epoch: int = Field(ge=0)
    seq: int = Field(ge=0)
    nonce: str = Field(min_length=8, max_length=128)
    timestamp_ms: int = Field(ge=0)
    payload: dict[str, Any] = Field(default_factory=dict)


class HeartbeatPayload(_FrozenModel):
    """Deadman heartbeat emitted periodically by daemon/worker components."""

    component: str = Field(min_length=1, max_length=64)
    pid: int = Field(ge=1)
    session_id: int = Field(default=0, ge=0)
    kill_epoch: int = Field(ge=0)
    status: Literal["healthy", "degraded", "halted"] = "healthy"
    timestamp_ms: int = Field(ge=0)
    active_tasks: int = Field(default=0, ge=0)
    detail: str = ""


class AuditRecord(_FrozenModel):
    """Hash-chained append-only audit log entry."""

    seq: int = Field(ge=1)
    timestamp_utc: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    action: str = Field(min_length=1)
    decision: str = Field(min_length=1)
    kill_epoch: int = Field(ge=0)
    taint_level: TaintLevel = TaintLevel.TRUSTED_OWNER
    side_effect_class: SideEffectClass | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str
    entry_hash: str

    @field_validator("prev_hash", "entry_hash")
    @classmethod
    def _validate_hash(cls, value: str) -> str:
        if not _SHA256_HEX_RE.match(value):
            raise ValueError("hash fields must be 64 lowercase hexadecimal characters")
        return value


class KillState(_FrozenModel):
    """Monotonic global kill-switch state persisted atomically."""

    kill_epoch: int = Field(ge=0)
    killed: bool = False
    reason: str = ""
    triggered_by: str = ""
    updated_at_utc: str = Field(min_length=1)


class TaintedValue(BaseModel, Generic[T]):
    """Immutable value carrying a monotonic taint label and provenance chain."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: T
    taint: TaintLevel
    source: str = Field(min_length=1)
    provenance: tuple[str, ...] = ()

    def join(self, other_taint: TaintLevel, source: str | None = None) -> TaintedValue[T]:
        """Return a new TaintedValue with taint raised monotonically."""
        next_taint = join_taint(self.taint, other_taint)
        next_provenance = self.provenance if source is None else (*self.provenance, source)
        return TaintedValue(
            value=self.value,
            taint=next_taint,
            source=self.source,
            provenance=next_provenance,
        )
