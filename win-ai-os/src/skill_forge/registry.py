"""Signed-digest skill registry with verified promotion, drift quarantine, and Tier-0 matching."""

from __future__ import annotations

import hmac
import json
import re
import sqlite3
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from common.schemas import SideEffectClass

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SKILL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_WS_RE = re.compile(r"\s+")

_REGISTRY_DDL = """
CREATE TABLE IF NOT EXISTS skills (
    skill_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    triggers_json TEXT NOT NULL,
    side_effect_class TEXT NOT NULL,
    egress_allowed INTEGER NOT NULL,
    code_sha256 TEXT NOT NULL,
    schema_fingerprint TEXT NOT NULL,
    params_schema_json TEXT NOT NULL,
    pre_condition TEXT NOT NULL,
    post_condition TEXT NOT NULL,
    rollback_hint TEXT NOT NULL,
    status TEXT NOT NULL,
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    parent_version INTEGER,
    sandbox_sha256 TEXT,
    sandbox_profile TEXT,
    sandbox_validated_at TEXT,
    approved_by TEXT,
    approved_at TEXT,
    quarantine_reason TEXT,
    PRIMARY KEY (skill_id, version)
);
CREATE INDEX IF NOT EXISTS idx_skills_status ON skills(status);

CREATE TABLE IF NOT EXISTS skill_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    ts TEXT NOT NULL
);
"""


class SkillStatus(StrEnum):
    """Lifecycle states for a synthesized skill version."""

    DRAFT = "draft"
    SANDBOX_PASSED = "sandbox_passed"
    APPROVED = "approved"
    QUARANTINED = "quarantined"
    SUPERSEDED = "superseded"


class SkillRegistryError(RuntimeError):
    """Base error for skill registry policy and persistence failures."""


class SkillNotFoundError(SkillRegistryError):
    """Raised when a requested skill ID or version does not exist."""


class PromotionError(SkillRegistryError):
    """Raised when a skill promotion violates sandbox verification or digest invariants."""


class SkillManifest(BaseModel):
    """Immutable metadata contract for a versioned WinAI-OS skill."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    skill_id: str
    version: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(min_length=1, max_length=1024)
    triggers: tuple[str, ...] = Field(min_length=1)
    side_effect_class: SideEffectClass
    egress_allowed: bool = False
    code_sha256: str
    schema_fingerprint: str = Field(min_length=1, max_length=128)
    params_schema: dict[str, Any] = Field(default_factory=dict)
    pre_condition: str = Field(min_length=1)
    post_condition: str = Field(min_length=1)
    rollback_hint: str = Field(min_length=1)
    status: SkillStatus = SkillStatus.DRAFT
    success_count: int = Field(default=0, ge=0)
    failure_count: int = Field(default=0, ge=0)
    consecutive_failures: int = Field(default=0, ge=0)
    created_at: str = Field(min_length=1)

    @field_validator("skill_id")
    @classmethod
    def _validate_skill_id(cls, value: str) -> str:
        if not _SKILL_ID_RE.match(value):
            raise ValueError(f"invalid skill_id {value!r}")
        return value

    @field_validator("code_sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        if not _SHA256_HEX_RE.match(value):
            raise ValueError("code_sha256 must be 64 lowercase hexadecimal characters")
        return value

    @field_validator("triggers")
    @classmethod
    def _validate_triggers(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(t.strip() for t in value if t.strip())
        if not cleaned:
            raise ValueError("triggers must include at least one non-blank phrase")
        return cleaned

    @property
    def success_rate(self) -> float | None:
        """Return rolling success rate in [0.0, 1.0], or None if never executed."""
        total = self.success_count + self.failure_count
        if total == 0:
            return None
        return self.success_count / total


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_text(text: str) -> str:
    return _WS_RE.sub(" ", text.strip().lower())


def _row_to_manifest(row: sqlite3.Row) -> SkillManifest:
    return SkillManifest(
        skill_id=str(row["skill_id"]),
        version=int(row["version"]),
        name=str(row["name"]),
        description=str(row["description"]),
        triggers=tuple(json.loads(str(row["triggers_json"]))),
        side_effect_class=SideEffectClass(str(row["side_effect_class"])),
        egress_allowed=bool(int(row["egress_allowed"])),
        code_sha256=str(row["code_sha256"]),
        schema_fingerprint=str(row["schema_fingerprint"]),
        params_schema=json.loads(str(row["params_schema_json"])),
        pre_condition=str(row["pre_condition"]),
        post_condition=str(row["post_condition"]),
        rollback_hint=str(row["rollback_hint"]),
        status=SkillStatus(str(row["status"])),
        success_count=int(row["success_count"]),
        failure_count=int(row["failure_count"]),
        consecutive_failures=int(row["consecutive_failures"]),
        created_at=str(row["created_at"]),
    )


class SkillRegistry:
    """SQLite WAL (synchronous=FULL) skill lifecycle store and Tier-0 CachedSkillMatcher."""

    def __init__(
        self,
        db_path: Path | str = ":memory:",
        *,
        drift_consecutive_limit: int = 2,
        drift_min_runs: int = 5,
        drift_min_rate: float = 0.80,
    ) -> None:
        if drift_consecutive_limit < 1:
            raise ValueError("drift_consecutive_limit must be >= 1")
        if drift_min_runs < 1:
            raise ValueError("drift_min_runs must be >= 1")
        if not 0.0 <= drift_min_rate <= 1.0:
            raise ValueError("drift_min_rate must be within [0.0, 1.0]")
        self._db_target = str(db_path)
        if self._db_target != ":memory:":
            Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
        self._drift_consecutive_limit = drift_consecutive_limit
        self._drift_min_runs = drift_min_runs
        self._drift_min_rate = drift_min_rate
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self._db_target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._approved_cache: list[tuple[str, tuple[str, ...]]] = []
        self._init_db()
        self._refresh_approved_cache()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=FULL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(_REGISTRY_DDL)
            self._conn.commit()

    def _log_event(
        self,
        skill_id: str,
        version: int,
        event_type: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO skill_events (skill_id, version, event_type, detail_json, ts)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                skill_id,
                version,
                event_type,
                json.dumps(detail or {}, sort_keys=True),
                _utc_now_iso(),
            ),
        )

    def _fetch_row(self, skill_id: str, version: int | None = None) -> sqlite3.Row:
        if version is None:
            row = self._conn.execute(
                "SELECT * FROM skills WHERE skill_id = ? ORDER BY version DESC LIMIT 1",
                (skill_id,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT * FROM skills WHERE skill_id = ? AND version = ?",
                (skill_id, version),
            ).fetchone()
        if row is None:
            label = skill_id if version is None else f"{skill_id}@v{version}"
            raise SkillNotFoundError(f"skill not found: {label}")
        return cast(sqlite3.Row, row)

    def _refresh_approved_cache(self) -> None:
        rows = self._conn.execute(
            """
            SELECT skill_id, name, triggers_json
            FROM skills
            WHERE status = ?
            ORDER BY skill_id ASC, version DESC
            """,
            (SkillStatus.APPROVED.value,),
        ).fetchall()
        seen: set[str] = set()
        entries: list[tuple[str, tuple[str, ...]]] = []
        for row in rows:
            sid = str(row["skill_id"])
            if sid in seen:
                continue
            seen.add(sid)
            raw_triggers = json.loads(str(row["triggers_json"]))
            norm_phrases = sorted(
                {_normalize_text(p) for p in raw_triggers if str(p).strip()}
                | {_normalize_text(str(row["name"]))},
                key=len,
                reverse=True,
            )
            entries.append((sid, tuple(norm_phrases)))
        self._approved_cache = entries

    def _insert_draft_row(self, manifest: SkillManifest, parent_version: int | None) -> None:
        self._conn.execute(
            """
            INSERT INTO skills (
                skill_id, version, name, description, triggers_json,
                side_effect_class, egress_allowed, code_sha256, schema_fingerprint,
                params_schema_json, pre_condition, post_condition, rollback_hint,
                status, success_count, failure_count, consecutive_failures,
                created_at, parent_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?)
            """,
            (
                manifest.skill_id,
                manifest.version,
                manifest.name,
                manifest.description,
                json.dumps(list(manifest.triggers)),
                manifest.side_effect_class.value,
                int(manifest.egress_allowed),
                manifest.code_sha256,
                manifest.schema_fingerprint,
                json.dumps(manifest.params_schema, sort_keys=True),
                manifest.pre_condition,
                manifest.post_condition,
                manifest.rollback_hint,
                SkillStatus.DRAFT.value,
                manifest.created_at,
                parent_version,
            ),
        )

    def register_draft(
        self,
        manifest: SkillManifest,
        *,
        parent_version: int | None = None,
    ) -> SkillManifest:
        """Persist a new skill version strictly in DRAFT status."""
        if manifest.status != SkillStatus.DRAFT:
            raise PromotionError(
                f"new skills must start in DRAFT status, got {manifest.status.value}"
            )
        if manifest.success_count or manifest.failure_count or manifest.consecutive_failures:
            raise SkillRegistryError("new DRAFT skills must start with zero execution counters")
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM skills WHERE skill_id = ? AND version = ?",
                (manifest.skill_id, manifest.version),
            ).fetchone()
            if existing is not None:
                raise SkillRegistryError(
                    f"skill already registered: {manifest.skill_id}@v{manifest.version}"
                )
            self._insert_draft_row(manifest, parent_version)
            self._log_event(
                manifest.skill_id,
                manifest.version,
                "registered_draft",
                {"code_sha256": manifest.code_sha256, "parent_version": parent_version},
            )
            self._conn.commit()
            return _row_to_manifest(self._fetch_row(manifest.skill_id, manifest.version))

    def mark_sandbox_passed(
        self,
        skill_id: str,
        version: int,
        *,
        verified_sha256: str,
        profile: str = "subprocess_isolated",
    ) -> SkillManifest:
        """Mark a DRAFT skill SANDBOX_PASSED only when verified SHA-256 matches."""
        if not _SHA256_HEX_RE.match(verified_sha256):
            raise PromotionError("verified_sha256 must be 64 lowercase hex characters")
        with self._lock:
            row = self._fetch_row(skill_id, version)
            current_status = SkillStatus(str(row["status"]))
            if current_status != SkillStatus.DRAFT:
                raise PromotionError(
                    "only DRAFT skills may transition to SANDBOX_PASSED, "
                    f"got {current_status.value}"
                )
            stored_sha = str(row["code_sha256"])
            if not hmac.compare_digest(stored_sha, verified_sha256):
                raise PromotionError("verified_sha256 does not match stored manifest code_sha256")
            self._conn.execute(
                """
                UPDATE skills
                SET status = ?, sandbox_sha256 = ?, sandbox_profile = ?, sandbox_validated_at = ?
                WHERE skill_id = ? AND version = ?
                """,
                (
                    SkillStatus.SANDBOX_PASSED.value,
                    verified_sha256,
                    profile,
                    _utc_now_iso(),
                    skill_id,
                    version,
                ),
            )
            self._log_event(
                skill_id,
                version,
                "sandbox_passed",
                {"verified_sha256": verified_sha256, "profile": profile},
            )
            self._conn.commit()
            return _row_to_manifest(self._fetch_row(skill_id, version))

    def _supersede_prior_approved(self, skill_id: str, version: int) -> None:
        prior = self._conn.execute(
            "SELECT version FROM skills WHERE skill_id = ? AND status = ? AND version != ?",
            (skill_id, SkillStatus.APPROVED.value, version),
        ).fetchall()
        for prior_row in prior:
            prior_ver = int(prior_row["version"])
            self._conn.execute(
                "UPDATE skills SET status = ? WHERE skill_id = ? AND version = ?",
                (SkillStatus.SUPERSEDED.value, skill_id, prior_ver),
            )
            self._log_event(skill_id, prior_ver, "superseded", {"by_version": version})

    def approve(
        self,
        skill_id: str,
        version: int,
        *,
        approved_by: str,
        expected_sha256: str | None = None,
    ) -> SkillManifest:
        """Promote a SANDBOX_PASSED skill to APPROVED after verifying digest integrity."""
        approver = approved_by.strip()
        if not approver:
            raise PromotionError("approved_by must not be blank")
        with self._lock:
            row = self._fetch_row(skill_id, version)
            current_status = SkillStatus(str(row["status"]))
            if current_status != SkillStatus.SANDBOX_PASSED:
                raise PromotionError(
                    f"cannot approve {skill_id}@v{version} from status {current_status.value}; "
                    "SANDBOX_PASSED is required"
                )
            stored_sha = str(row["code_sha256"])
            sandbox_sha = row["sandbox_sha256"]
            if not sandbox_sha or not hmac.compare_digest(str(sandbox_sha), stored_sha):
                raise PromotionError(
                    f"sandbox digest missing or mismatched for {skill_id}@v{version}"
                )
            if expected_sha256 is not None and not hmac.compare_digest(expected_sha256, stored_sha):
                raise PromotionError(f"expected_sha256 mismatch for {skill_id}@v{version}")
            self._supersede_prior_approved(skill_id, version)
            self._conn.execute(
                """
                UPDATE skills
                SET status = ?, approved_by = ?, approved_at = ?
                WHERE skill_id = ? AND version = ?
                """,
                (SkillStatus.APPROVED.value, approver, _utc_now_iso(), skill_id, version),
            )
            self._log_event(
                skill_id, version, "approved",
                {"approved_by": approver, "code_sha256": stored_sha},
            )
            self._conn.commit()
            self._refresh_approved_cache()
            return _row_to_manifest(self._fetch_row(skill_id, version))

    def _evaluate_drift(
        self,
        *,
        stored_fingerprint: str,
        current_fingerprint: str | None,
        success_count: int,
        failure_count: int,
        consecutive_failures: int,
    ) -> str | None:
        if current_fingerprint is not None and current_fingerprint != stored_fingerprint:
            return "schema_fingerprint_mismatch"
        if consecutive_failures >= self._drift_consecutive_limit:
            return "consecutive_failures_exceeded"
        total = success_count + failure_count
        if total >= self._drift_min_runs and (success_count / total) < self._drift_min_rate:
            return "rolling_success_rate_below_threshold"
        return None

    def _persist_outcome(
        self,
        skill_id: str,
        version: int,
        *,
        success_count: int,
        failure_count: int,
        consecutive: int,
        current_status: SkillStatus,
        next_status: SkillStatus,
        quarantine_reason: Any,
        ok: bool,
        post_condition_ok: bool,
        drift_reason: str | None,
    ) -> SkillManifest:
        self._conn.execute(
            """
            UPDATE skills
            SET success_count = ?, failure_count = ?, consecutive_failures = ?,
                status = ?, quarantine_reason = ?
            WHERE skill_id = ? AND version = ?
            """,
            (
                success_count, failure_count, consecutive,
                next_status.value, quarantine_reason, skill_id, version,
            ),
        )
        self._log_event(
            skill_id, version, "outcome_recorded",
            {"ok": ok, "post_condition_ok": post_condition_ok, "drift_reason": drift_reason},
        )
        if next_status == SkillStatus.QUARANTINED and current_status != SkillStatus.QUARANTINED:
            self._log_event(skill_id, version, "auto_quarantined", {"reason": drift_reason})
        self._conn.commit()
        if next_status != current_status:
            self._refresh_approved_cache()
        return _row_to_manifest(self._fetch_row(skill_id, version))

    def record_outcome(
        self,
        skill_id: str,
        version: int,
        *,
        ok: bool,
        post_condition_ok: bool,
        current_fingerprint: str | None = None,
    ) -> SkillManifest:
        """Update execution counters and auto-quarantine on drift or repeated failure."""
        run_ok = ok and post_condition_ok
        with self._lock:
            row = self._fetch_row(skill_id, version)
            success_count = int(row["success_count"]) + (1 if run_ok else 0)
            failure_count = int(row["failure_count"]) + (0 if run_ok else 1)
            consecutive = 0 if run_ok else int(row["consecutive_failures"]) + 1
            current_status = SkillStatus(str(row["status"]))
            drift_reason = self._evaluate_drift(
                stored_fingerprint=str(row["schema_fingerprint"]),
                current_fingerprint=current_fingerprint,
                success_count=success_count,
                failure_count=failure_count,
                consecutive_failures=consecutive,
            )
            next_status = current_status
            quarantine_reason = row["quarantine_reason"]
            if drift_reason is not None and current_status in (
                SkillStatus.APPROVED,
                SkillStatus.SANDBOX_PASSED,
            ):
                next_status = SkillStatus.QUARANTINED
                quarantine_reason = drift_reason
            return self._persist_outcome(
                skill_id, version,
                success_count=success_count, failure_count=failure_count,
                consecutive=consecutive, current_status=current_status,
                next_status=next_status, quarantine_reason=quarantine_reason,
                ok=ok, post_condition_ok=post_condition_ok, drift_reason=drift_reason,
            )

    def propose_repair(
        self,
        skill_id: str,
        failed_version: int,
        new_manifest: SkillManifest,
    ) -> SkillManifest:
        """Register a candidate repair v(N+1) strictly as DRAFT linked to failed_version."""
        with self._lock:
            self._fetch_row(skill_id, failed_version)
            if new_manifest.skill_id != skill_id:
                raise SkillRegistryError(
                    f"repair manifest skill_id {new_manifest.skill_id!r} != {skill_id!r}"
                )
            if new_manifest.version <= failed_version:
                raise SkillRegistryError(
                    f"repair version {new_manifest.version} must exceed {failed_version}"
                )
            registered = self.register_draft(new_manifest, parent_version=failed_version)
            self._log_event(
                skill_id,
                new_manifest.version,
                "repair_proposed",
                {"failed_version": failed_version},
            )
            self._conn.commit()
            return registered

    def get(self, skill_id: str, version: int | None = None) -> SkillManifest:
        """Return the manifest for skill_id (latest version if version is omitted)."""
        with self._lock:
            return _row_to_manifest(self._fetch_row(skill_id, version))

    def get_approved(self, skill_id: str) -> SkillManifest | None:
        """Return the active APPROVED manifest for skill_id, or None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM skills WHERE skill_id = ? AND status = ? "
                "ORDER BY version DESC LIMIT 1",
                (skill_id, SkillStatus.APPROVED.value),
            ).fetchone()
            return None if row is None else _row_to_manifest(row)

    def list_skills(
        self,
        *,
        status: SkillStatus | None = None,
        skill_id: str | None = None,
    ) -> list[SkillManifest]:
        """List registered skill manifests filtered optionally by status and skill_id."""
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if skill_id is not None:
            clauses.append("skill_id = ?")
            params.append(skill_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM skills {where} ORDER BY skill_id ASC, version DESC"  # noqa: S608
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [_row_to_manifest(row) for row in rows]

    def events(self, skill_id: str | None = None) -> list[dict[str, Any]]:
        """Return chronological lifecycle audit events."""
        with self._lock:
            if skill_id is None:
                rows = self._conn.execute("SELECT * FROM skill_events ORDER BY seq ASC").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM skill_events WHERE skill_id = ? ORDER BY seq ASC",
                    (skill_id,),
                ).fetchall()
        return [
            {
                "seq": int(row["seq"]),
                "skill_id": str(row["skill_id"]),
                "version": int(row["version"]),
                "event_type": str(row["event_type"]),
                "detail": json.loads(str(row["detail_json"])),
                "ts": str(row["ts"]),
            }
            for row in rows
        ]

    def match(self, goal: str, *, context: Mapping[str, Any] | None = None) -> str | None:
        """Match goal against APPROVED Tier-0 skills only (CachedSkillMatcher protocol)."""
        _ = context
        normalized_goal = _normalize_text(goal)
        if not normalized_goal:
            return None
        best_skill: str | None = None
        best_len = 0
        with self._lock:
            candidates = list(self._approved_cache)
        for sid, phrases in candidates:
            if sid in normalized_goal and len(sid) > best_len:
                best_skill = sid
                best_len = len(sid)
            for phrase in phrases:
                if phrase and phrase in normalized_goal and len(phrase) > best_len:
                    best_skill = sid
                    best_len = len(phrase)
                    break
        return best_skill

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SkillRegistry:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
