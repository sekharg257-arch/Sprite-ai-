"""Passkey/WebAuthn step-up authentication challenge manager and mock verifier."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field, field_validator

from common.schemas import canonical_json_bytes

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_DEFAULT_RP_ID = "winai-os.local"
_DEFAULT_ORIGIN = "https://winai-os.local"


class StepUpError(RuntimeError):
    """Raised when a step-up challenge cannot be issued due to invalid parameters."""


class StepUpChallenge(BaseModel):
    """Immutable single-use WebAuthn/passkey step-up challenge bound to args_sha256."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    challenge_id: str = Field(min_length=8, max_length=128)
    nonce: str = Field(min_length=16, max_length=128)
    purpose: str = Field(min_length=1, max_length=128)
    args_sha256: str
    rp_id: str = Field(min_length=1, max_length=128)
    origin: str = Field(min_length=1, max_length=256)
    issued_at: datetime
    expires_at: datetime

    @field_validator("args_sha256")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        if not _SHA256_HEX_RE.match(value):
            raise ValueError("args_sha256 must be 64 lowercase hexadecimal characters")
        return value


class StepUpAssertion(BaseModel):
    """Immutable authenticator assertion submitted to complete step-up verification."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    challenge_id: str = Field(min_length=8, max_length=128)
    nonce: str = Field(min_length=16, max_length=128)
    purpose: str = Field(min_length=1, max_length=128)
    args_sha256: str
    rp_id: str = Field(min_length=1, max_length=128)
    origin: str = Field(min_length=1, max_length=256)
    credential_id: str = Field(min_length=4, max_length=128)
    user_verified: bool
    signature_b64: str = Field(min_length=16, max_length=256)
    counter: int = Field(ge=0)

    @field_validator("args_sha256")
    @classmethod
    def _validate_sha(cls, value: str) -> str:
        if not _SHA256_HEX_RE.match(value):
            raise ValueError("args_sha256 must be 64 lowercase hexadecimal characters")
        return value


class StepUpResult(BaseModel):
    """Fail-closed verification outcome emitted by StepUpManager."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verified: bool
    reason: str
    challenge_id: str
    purpose: str
    args_sha256: str


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _assertion_signing_bytes(
    *,
    challenge_id: str,
    nonce: str,
    purpose: str,
    args_sha256: str,
    rp_id: str,
    origin: str,
    credential_id: str,
    user_verified: bool,
    counter: int,
) -> bytes:
    payload = {
        "challenge_id": challenge_id,
        "nonce": nonce,
        "purpose": purpose,
        "args_sha256": args_sha256,
        "rp_id": rp_id,
        "origin": origin,
        "credential_id": credential_id,
        "user_verified": user_verified,
        "counter": counter,
    }
    return canonical_json_bytes(payload)


class StepUpVerifier(ABC):
    """Abstract passkey/WebAuthn assertion verifier."""

    @abstractmethod
    def verify(self, challenge: StepUpChallenge, assertion: StepUpAssertion) -> tuple[bool, str]:
        """Verify cryptographic assertion binding, user presence/verification, and counter."""


class MockPasskeyVerifier(StepUpVerifier):
    """Deterministic HMAC-backed passkey verifier for unit tests and dev simulation."""

    def __init__(
        self,
        *,
        credential_id: str = "cred-owner-dev-01",
        signing_secret: bytes | None = None,
    ) -> None:
        self._credential_id = credential_id
        self._secret = signing_secret if signing_secret is not None else secrets.token_bytes(32)
        self._lock = threading.RLock()
        self._last_counter: dict[str, int] = {credential_id: 0}
        self._next_counter: dict[str, int] = {credential_id: 1}

    @property
    def credential_id(self) -> str:
        """Return the enrolled mock passkey credential identifier."""
        return self._credential_id

    def _compute_sig_b64(self, msg: bytes) -> str:
        digest = hmac.new(self._secret, msg, hashlib.sha256).digest()
        return base64.b64encode(digest).decode("ascii")

    def sign_assertion(
        self,
        challenge: StepUpChallenge,
        *,
        credential_id: str | None = None,
        user_verified: bool = True,
        rp_id: str | None = None,
        origin: str | None = None,
        purpose: str | None = None,
        args_sha256: str | None = None,
        nonce: str | None = None,
        counter: int | None = None,
    ) -> StepUpAssertion:
        """Create a signed mock passkey assertion (supports field overrides for negative tests)."""
        cred = self._credential_id if credential_id is None else credential_id
        with self._lock:
            if counter is None:
                use_counter = self._next_counter.get(cred, 1)
                self._next_counter[cred] = use_counter + 1
            else:
                use_counter = counter
        eff_rp = challenge.rp_id if rp_id is None else rp_id
        eff_origin = challenge.origin if origin is None else origin
        eff_purpose = challenge.purpose if purpose is None else purpose
        eff_args = challenge.args_sha256 if args_sha256 is None else args_sha256
        eff_nonce = challenge.nonce if nonce is None else nonce
        msg = _assertion_signing_bytes(
            challenge_id=challenge.challenge_id,
            nonce=eff_nonce,
            purpose=eff_purpose,
            args_sha256=eff_args,
            rp_id=eff_rp,
            origin=eff_origin,
            credential_id=cred,
            user_verified=user_verified,
            counter=use_counter,
        )
        return StepUpAssertion(
            challenge_id=challenge.challenge_id,
            nonce=eff_nonce,
            purpose=eff_purpose,
            args_sha256=eff_args,
            rp_id=eff_rp,
            origin=eff_origin,
            credential_id=cred,
            user_verified=user_verified,
            signature_b64=self._compute_sig_b64(msg),
            counter=use_counter,
        )

    def verify(self, challenge: StepUpChallenge, assertion: StepUpAssertion) -> tuple[bool, str]:
        """Verify RP-ID, origin, purpose, args hash, UV flag, signature, and monotonic counter."""
        if not hmac.compare_digest(assertion.credential_id, self._credential_id):
            return False, "unknown_credential"
        if not hmac.compare_digest(assertion.rp_id, challenge.rp_id):
            return False, "rp_id_mismatch"
        if not hmac.compare_digest(assertion.origin, challenge.origin):
            return False, "origin_mismatch"
        if not hmac.compare_digest(assertion.nonce, challenge.nonce):
            return False, "nonce_mismatch"
        if not hmac.compare_digest(assertion.purpose, challenge.purpose):
            return False, "purpose_mismatch"
        if not hmac.compare_digest(assertion.args_sha256, challenge.args_sha256):
            return False, "args_sha256_mismatch"
        if not assertion.user_verified:
            return False, "user_not_verified"

        msg = _assertion_signing_bytes(
            challenge_id=assertion.challenge_id,
            nonce=assertion.nonce,
            purpose=assertion.purpose,
            args_sha256=assertion.args_sha256,
            rp_id=assertion.rp_id,
            origin=assertion.origin,
            credential_id=assertion.credential_id,
            user_verified=assertion.user_verified,
            counter=assertion.counter,
        )
        expected_sig = self._compute_sig_b64(msg)
        if not hmac.compare_digest(assertion.signature_b64, expected_sig):
            return False, "invalid_assertion_signature"

        with self._lock:
            prev_counter = self._last_counter.get(assertion.credential_id, 0)
            if assertion.counter <= prev_counter:
                return False, "counter_replay_detected"
            self._last_counter[assertion.credential_id] = assertion.counter
        return True, "ok"


class StepUpManager:
    """Issues single-use step-up challenges and fails closed on replay, expiry, or mismatch."""

    def __init__(
        self,
        verifier: StepUpVerifier | None = None,
        *,
        rp_id: str = _DEFAULT_RP_ID,
        origin: str = _DEFAULT_ORIGIN,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._verifier: StepUpVerifier = (
            verifier if verifier is not None else MockPasskeyVerifier()
        )
        self._rp_id = rp_id
        self._origin = origin
        self._clock = clock
        self._lock = threading.RLock()
        self._challenges: dict[str, StepUpChallenge] = {}
        self._consumed: set[str] = set()

    def issue_challenge(
        self,
        purpose: str,
        args_sha256: str,
        ttl_seconds: int = 60,
    ) -> StepUpChallenge:
        """Issue a single-use passkey challenge bound to purpose and args_sha256."""
        clean_purpose = purpose.strip()
        if not clean_purpose:
            raise StepUpError("purpose must not be blank")
        if not _SHA256_HEX_RE.match(args_sha256):
            raise StepUpError("args_sha256 must be 64 lowercase hexadecimal characters")
        if ttl_seconds < 1 or ttl_seconds > 300:
            raise StepUpError("ttl_seconds must be between 1 and 300")

        now = self._clock()
        challenge = StepUpChallenge(
            challenge_id=secrets.token_hex(16),
            nonce=secrets.token_hex(16),
            purpose=clean_purpose,
            args_sha256=args_sha256,
            rp_id=self._rp_id,
            origin=self._origin,
            issued_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        with self._lock:
            self._challenges[challenge.challenge_id] = challenge
        return challenge

    def _consume_challenge(
        self, challenge_id: str
    ) -> tuple[StepUpChallenge | None, str]:
        with self._lock:
            challenge = self._challenges.get(challenge_id)
            if challenge is None:
                return None, "unknown_challenge"
            if challenge_id in self._consumed:
                return challenge, "challenge_replayed"
            self._consumed.add(challenge_id)
            if self._clock() >= challenge.expires_at:
                return challenge, "challenge_expired"
            return challenge, "ok"

    def _check_bindings(
        self, challenge: StepUpChallenge, assertion: StepUpAssertion
    ) -> tuple[bool, str]:
        if not hmac.compare_digest(assertion.challenge_id, challenge.challenge_id):
            return False, "challenge_id_mismatch"
        if not hmac.compare_digest(assertion.purpose, challenge.purpose):
            return False, "purpose_mismatch"
        if not hmac.compare_digest(assertion.args_sha256, challenge.args_sha256):
            return False, "args_sha256_mismatch"
        return self._verifier.verify(challenge, assertion)

    def verify_assertion(
        self,
        challenge_id: str,
        assertion: StepUpAssertion,
    ) -> StepUpResult:
        """Verify an assertion fail-closed and enforce single-use challenge consumption."""
        challenge, status = self._consume_challenge(challenge_id)
        if challenge is None:
            return StepUpResult(
                verified=False, reason=status, challenge_id=challenge_id, purpose="", args_sha256=""
            )
        if status != "ok":
            return StepUpResult(
                verified=False,
                reason=status,
                challenge_id=challenge_id,
                purpose=challenge.purpose,
                args_sha256=challenge.args_sha256,
            )
        try:
            ok, reason = self._check_bindings(challenge, assertion)
        except Exception:
            ok, reason = False, "stepup_verification_error"
        return StepUpResult(
            verified=ok,
            reason=reason,
            challenge_id=challenge_id,
            purpose=challenge.purpose,
            args_sha256=challenge.args_sha256,
        )
