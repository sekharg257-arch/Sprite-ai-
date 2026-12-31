"""Ed25519 capability lease issuer/verifier with SQLite WAL(FULL) jti replay protection."""

from __future__ import annotations

import base64
import hmac
import secrets
import sqlite3
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict, Field

from common.config import PolicyConfig
from common.schemas import (
    CapabilityLease,
    SideEffectClass,
    TaintLevel,
    canonical_json_bytes,
    sha256_hex,
)
from watchdog.supervisor import KillSwitchEpoch

_LEASE_DDL = """
CREATE TABLE IF NOT EXISTS lease_usage (
    jti TEXT PRIMARY KEY,
    dag_run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    args_sha256 TEXT NOT NULL,
    side_effect_class TEXT NOT NULL,
    kill_epoch INTEGER NOT NULL,
    call_count INTEGER NOT NULL DEFAULT 0,
    max_calls INTEGER NOT NULL,
    issued_at_utc TEXT NOT NULL,
    expires_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revoked_leases (
    jti TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    revoked_at_utc TEXT NOT NULL
);
"""


class LeaseError(RuntimeError):
    """Raised when a capability lease cannot be issued due to unsafe parameters."""


class SignedLease(BaseModel):
    """Ed25519-signed CapabilityLease envelope verifiable with only the public key."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease: CapabilityLease
    node_id: str = Field(min_length=1, max_length=128)
    taint: TaintLevel
    key_id: str = Field(min_length=16, max_length=64)
    signature_b64: str = Field(min_length=16, max_length=128)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _compute_args_sha256(args: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json_bytes(dict(args)))


def _canonical_signing_bytes(
    *,
    lease: CapabilityLease,
    node_id: str,
    taint: TaintLevel,
    key_id: str,
) -> bytes:
    payload = {
        "jti": lease.jti,
        "dag_run_id": lease.run_id,
        "node_id": node_id,
        "tool_name": lease.tool_name,
        "side_effect_class": lease.side_effect_class.value,
        "args_sha256": lease.args_sha256,
        "kill_epoch": lease.kill_epoch,
        "taint": int(taint),
        "taint_ceiling": int(lease.taint_ceiling),
        "issued_at": lease.issued_at.isoformat(),
        "expires_at": lease.expires_at.isoformat(),
        "max_calls": lease.max_calls,
        "key_id": key_id,
    }
    return canonical_json_bytes(payload)


def _load_private_key(raw_key: Ed25519PrivateKey | bytes | None) -> Ed25519PrivateKey:
    if raw_key is None:
        return Ed25519PrivateKey.generate()
    if isinstance(raw_key, Ed25519PrivateKey):
        return raw_key
    if len(raw_key) == 32:
        return Ed25519PrivateKey.from_private_bytes(raw_key)
    loaded = serialization.load_pem_private_key(raw_key, password=None)
    if not isinstance(loaded, Ed25519PrivateKey):
        raise LeaseError("provided private key is not Ed25519")
    return loaded


def _load_public_key(raw_key: Ed25519PublicKey | bytes) -> Ed25519PublicKey:
    if isinstance(raw_key, Ed25519PublicKey):
        return raw_key
    if len(raw_key) == 32:
        return Ed25519PublicKey.from_public_bytes(raw_key)
    loaded = serialization.load_pem_public_key(raw_key)
    if not isinstance(loaded, Ed25519PublicKey):
        raise LeaseError("provided public key is not Ed25519")
    return loaded


def _public_key_bytes(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def verify_lease_signature(
    signed_lease: SignedLease,
    public_key: Ed25519PublicKey | bytes,
) -> bool:
    """Verify an Ed25519 SignedLease using only the public key (safe for workers)."""
    try:
        pub = _load_public_key(public_key)
        expected_key_id = sha256_hex(_public_key_bytes(pub))[:16]
        if not hmac.compare_digest(signed_lease.key_id, expected_key_id):
            return False
        signature = base64.b64decode(signed_lease.signature_b64, validate=True)
        if len(signature) != 64:
            return False
        message = _canonical_signing_bytes(
            lease=signed_lease.lease,
            node_id=signed_lease.node_id,
            taint=signed_lease.taint,
            key_id=signed_lease.key_id,
        )
        pub.verify(signature, message)
        return True
    except (InvalidSignature, ValueError, LeaseError):
        return False


class LeaseManager:
    """Issues and atomically verifies/consumes Ed25519 capability leases."""

    def __init__(
        self,
        kill_epoch: KillSwitchEpoch,
        db_path: Path | str = ":memory:",
        private_key: Ed25519PrivateKey | bytes | None = None,
        *,
        policy_config: PolicyConfig | None = None,
        clock: Callable[[], datetime] = _utc_now,
        max_clock_skew_seconds: int = 5,
    ) -> None:
        self._kill_epoch = kill_epoch
        self._private_key = _load_private_key(private_key)
        self._public_key = self._private_key.public_key()
        self._public_key_raw = _public_key_bytes(self._public_key)
        self._key_id = sha256_hex(self._public_key_raw)[:16]
        self._policy = policy_config
        self._clock = clock
        self._clock_skew = timedelta(seconds=max_clock_skew_seconds)
        self._lock = threading.RLock()
        self._db_target = str(db_path)
        if self._db_target != ":memory:":
            Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=FULL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(_LEASE_DDL)
            self._conn.commit()

    @property
    def public_key(self) -> Ed25519PublicKey:
        """Expose the Ed25519 public key for worker-side verification."""
        return self._public_key

    @property
    def public_key_bytes(self) -> bytes:
        """Expose raw 32-byte Ed25519 public key bytes without exposing signing material."""
        return self._public_key_raw

    @property
    def key_id(self) -> str:
        """Return the short SHA-256 fingerprint identifying this signing key."""
        return self._key_id

    def _validate_limits(
        self,
        side_effect_class: SideEffectClass,
        ttl_seconds: int,
        max_calls: int,
    ) -> None:
        if ttl_seconds < 1 or ttl_seconds > 3600:
            raise LeaseError("ttl_seconds must be between 1 and 3600")
        if max_calls < 1:
            raise LeaseError("max_calls must be >= 1")
        if self._policy is not None:
            side_cfg = self._policy.side_effect_classes.get(side_effect_class.value)
            if side_cfg is None:
                raise LeaseError(f"missing policy for {side_effect_class.value}")
            if ttl_seconds > side_cfg.max_ttl_seconds:
                raise LeaseError(
                    f"ttl_seconds {ttl_seconds} exceeds policy cap {side_cfg.max_ttl_seconds}"
                )
            if max_calls > side_cfg.max_calls:
                raise LeaseError(
                    f"max_calls {max_calls} exceeds policy cap {side_cfg.max_calls}"
                )

    def _record_issued_lease(self, signed: SignedLease) -> None:
        lease = signed.lease
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO lease_usage (
                    jti, dag_run_id, node_id, tool_name, args_sha256,
                    side_effect_class, kill_epoch, call_count, max_calls,
                    issued_at_utc, expires_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    lease.jti,
                    lease.run_id,
                    signed.node_id,
                    lease.tool_name,
                    lease.args_sha256,
                    lease.side_effect_class.value,
                    lease.kill_epoch,
                    lease.max_calls,
                    lease.issued_at.isoformat(),
                    lease.expires_at.isoformat(),
                ),
            )
            self._conn.commit()

    def issue_lease(
        self,
        dag_run_id: str,
        node_id: str,
        tool_name: str,
        args: Mapping[str, Any],
        side_effect_class: SideEffectClass,
        ttl_seconds: int = 30,
        max_calls: int = 1,
        taint: TaintLevel = TaintLevel.TRUSTED_OWNER,
    ) -> SignedLease:
        """Issue an Ed25519-signed capability lease bound to args_sha256 and kill_epoch."""
        self._validate_limits(side_effect_class, ttl_seconds, max_calls)
        state = self._kill_epoch.state()
        if state.killed:
            raise LeaseError("cannot issue lease while kill_switch is active")
        now = self._clock()
        unsigned = CapabilityLease(
            jti=secrets.token_hex(16),
            tool_name=tool_name,
            side_effect_class=side_effect_class,
            args_sha256=_compute_args_sha256(args),
            run_id=dag_run_id,
            kill_epoch=state.kill_epoch,
            taint_ceiling=taint,
            issued_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
            max_calls=max_calls,
            signature="",
        )
        msg = _canonical_signing_bytes(
            lease=unsigned, node_id=node_id, taint=taint, key_id=self._key_id
        )
        sig_b64 = base64.b64encode(self._private_key.sign(msg)).decode("ascii")
        signed = SignedLease(
            lease=unsigned.model_copy(update={"signature": sig_b64}),
            node_id=node_id,
            taint=taint,
            key_id=self._key_id,
            signature_b64=sig_b64,
        )
        self._record_issued_lease(signed)
        return signed

    def _consume_in_db(
        self,
        lease: CapabilityLease,
        expected_args_sha256: str,
    ) -> tuple[bool, str]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                revoked = self._conn.execute(
                    "SELECT 1 FROM revoked_leases WHERE jti = ?",
                    (lease.jti,),
                ).fetchone()
                if revoked is not None:
                    self._conn.rollback()
                    return False, "lease_revoked"

                row = self._conn.execute(
                    "SELECT tool_name, args_sha256, side_effect_class, kill_epoch, "
                    "call_count, max_calls FROM lease_usage WHERE jti = ?",
                    (lease.jti,),
                ).fetchone()
                if row is None:
                    self._conn.rollback()
                    return False, "unknown_lease_jti"

                if (
                    not hmac.compare_digest(str(row["tool_name"]), lease.tool_name)
                    or not hmac.compare_digest(str(row["args_sha256"]), expected_args_sha256)
                    or str(row["side_effect_class"]) != lease.side_effect_class.value
                    or int(row["kill_epoch"]) != lease.kill_epoch
                    or int(row["max_calls"]) != lease.max_calls
                ):
                    self._conn.rollback()
                    return False, "lease_ledger_mismatch"

                cursor = self._conn.execute(
                    "UPDATE lease_usage SET call_count = call_count + 1 "
                    "WHERE jti = ? AND call_count < max_calls",
                    (lease.jti,),
                )
                if cursor.rowcount != 1:
                    self._conn.rollback()
                    return False, "lease_exhausted_or_replayed"

                self._conn.commit()
                return True, "ok"
            except Exception:
                self._conn.rollback()
                return False, "lease_db_error"

    def verify_and_consume(
        self,
        signed_lease: SignedLease,
        *,
        tool_name: str,
        args: Mapping[str, Any],
        side_effect_class: SideEffectClass,
    ) -> tuple[bool, str]:
        """Verify Ed25519 signature, epoch, expiry, args hash, and atomically consume one call."""
        try:
            if not isinstance(signed_lease, SignedLease):
                return False, "invalid_lease_type"
            state = self._kill_epoch.state()
            if state.killed:
                return False, "kill_switch_active"

            lease = signed_lease.lease
            if lease.kill_epoch != state.kill_epoch:
                return False, "kill_epoch_mismatch"

            if not verify_lease_signature(signed_lease, self._public_key):
                return False, "invalid_signature"

            now = self._clock()
            if now >= lease.expires_at:
                return False, "lease_expired"
            if now + self._clock_skew < lease.issued_at:
                return False, "lease_not_yet_valid"

            if not hmac.compare_digest(lease.tool_name, tool_name):
                return False, "tool_name_mismatch"
            if lease.side_effect_class is not side_effect_class:
                return False, "side_effect_mismatch"

            expected_args_sha = _compute_args_sha256(args)
            if not hmac.compare_digest(lease.args_sha256, expected_args_sha):
                return False, "args_sha256_mismatch"

            return self._consume_in_db(lease, expected_args_sha)
        except Exception:
            return False, "lease_verification_error"

    def revoke(self, jti: str, reason: str = "revoked") -> bool:
        """Explicitly revoke a single lease jti in the durable SQLite ledger."""
        if not jti.strip():
            return False
        with self._lock:
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO revoked_leases (jti, reason, revoked_at_utc) "
                "VALUES (?, ?, ?)",
                (jti, reason[:256], self._clock().isoformat()),
            )
            self._conn.commit()
            return cursor.rowcount == 1

    def close(self) -> None:
        """Close the SQLite backing connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> LeaseManager:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
