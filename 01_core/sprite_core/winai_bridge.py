"""Unified in-process bridge wiring WinAI-OS zero-trust engines into SpriteAssistant."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _ensure_winai_path(root: Path) -> bool:
    """Idempotently add win-ai-os/src to sys.path when present under root."""
    src_dir = (root / "win-ai-os" / "src").resolve()
    if not src_dir.is_dir():
        return False
    src_str = str(src_dir)
    if src_str not in sys.path:
        sys.path.insert(0, src_str)
    return True


@dataclass(frozen=True)
class _WinAiModules:
    audit_store: type[Any]
    hybrid_rag: type[Any]
    ifc_quarantine: type[Any]
    kill_switch_epoch: type[Any]
    lease_manager: type[Any]
    loop_guard: type[Any]
    sandbox_runner: type[Any]
    secret_scrubber: type[Any]
    side_effect_class: type[Any]
    skill_registry: type[Any]
    skill_status: type[Any]
    source_kind: type[Any]
    taint_level: type[Any]
    taint_violation_error: type[BaseException]
    quarantine_error: type[BaseException]
    temporal_kg: type[Any]
    token_overlap_reranker: type[Any]
    assert_sink_allowed: Any
    forge_sample_skills: Any
    sample_skill_names: tuple[str, ...]


def _load_winai_modules() -> _WinAiModules:
    from brain.loop_guard import LoopGuard
    from common.schemas import SideEffectClass, TaintLevel
    from common.telemetry import AuditStore
    from common.vault import SecretScrubber
    from memory.hybrid_rag import HybridRagStore, TokenOverlapReranker
    from memory.temporal_kg import TemporalKnowledgeGraph
    from security.ifc_quarantine import (
        IFCQuarantine,
        QuarantineError,
        SourceKind,
        TaintViolationError,
        assert_sink_allowed,
    )
    from security.lease_manager import LeaseManager
    from skill_forge.registry import SkillRegistry, SkillStatus
    from skill_forge.samples import SAMPLE_SKILL_NAMES, forge_sample_skills
    from skill_forge.sandbox_runner import SandboxRunner
    from watchdog.supervisor import KillSwitchEpoch

    return _WinAiModules(
        audit_store=AuditStore,
        hybrid_rag=HybridRagStore,
        ifc_quarantine=IFCQuarantine,
        kill_switch_epoch=KillSwitchEpoch,
        lease_manager=LeaseManager,
        loop_guard=LoopGuard,
        sandbox_runner=SandboxRunner,
        secret_scrubber=SecretScrubber,
        side_effect_class=SideEffectClass,
        skill_registry=SkillRegistry,
        skill_status=SkillStatus,
        source_kind=SourceKind,
        taint_level=TaintLevel,
        taint_violation_error=TaintViolationError,
        quarantine_error=QuarantineError,
        temporal_kg=TemporalKnowledgeGraph,
        token_overlap_reranker=TokenOverlapReranker,
        assert_sink_allowed=assert_sink_allowed,
        forge_sample_skills=forge_sample_skills,
        sample_skill_names=SAMPLE_SKILL_NAMES,
    )


def _offline_status(pwa_available: bool, tg_locked: bool, tg_configured: bool) -> dict[str, Any]:
    return {
        "available": False,
        "kill_epoch": 0,
        "killed": False,
        "audit_chain_valid": False,
        "audit_count": 0,
        "lease_key_id": "",
        "kg_facts_count": 0,
        "rag_chunks_count": 0,
        "forged_skills_count": 0,
        "approved_skills_count": 0,
        "quarantined_skills_count": 0,
        "loop_guard_cooling": 0,
        "pwa_available": pwa_available,
        "pwa_url": "/pwa/",
        "telegram_locked": tg_locked,
        "telegram_configured": tg_configured,
    }


def _telegram_flags() -> tuple[bool, bool]:
    """Read Telegram owner-lock and token presence strictly as booleans."""
    token_set = bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip())
    owner_set = bool(os.environ.get("TELEGRAM_OWNER_ID", "").strip())
    return owner_set, token_set


class WinAiUnifiedEngine:
    """Facade exposing WinAI-OS zero-trust modules over isolated SQLite WAL files."""

    def __init__(self, data_dir: Path, *, root: Path, vault: Any | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.root = Path(root)
        self.vault = vault
        self.pwa_dir = self.root / "win-ai-os" / "src" / "interfaces" / "pwa"
        self.skill_staging_dir = self.data_dir / "winai_skill_staging"
        self.available = False
        self._mods: _WinAiModules | None = None
        self.kill_epoch: Any = None
        self.audit: Any = None
        self.leases: Any = None
        self.ifc: Any = None
        self.kg: Any = None
        self.rag: Any = None
        self.loop_guard: Any = None
        self.skill_registry: Any = None
        self.sandbox: Any = None
        self._init_engines()

    def _init_engines(self) -> None:
        if not _ensure_winai_path(self.root):
            return
        try:
            mods = _load_winai_modules()
        except ImportError:
            return
        self.data_dir.mkdir(parents=True, exist_ok=True)
        scrubber = mods.secret_scrubber()
        self.kill_epoch = mods.kill_switch_epoch(
            state_file=self.data_dir / "winai_kill_epoch.json",
            db_path=self.data_dir / "winai_kill_epoch.db",
        )
        self.audit = mods.audit_store(self.data_dir / "winai_audit.db", scrubber=scrubber)
        self.leases = mods.lease_manager(
            self.kill_epoch,
            db_path=self.data_dir / "winai_leases.db",
        )
        self.ifc = mods.ifc_quarantine()
        self.kg = mods.temporal_kg(self.data_dir / "winai_kg.db", scrubber=scrubber)
        self.rag = mods.hybrid_rag(
            self.data_dir / "winai_rag.db",
            reranker=mods.token_overlap_reranker(),
            scrubber=scrubber,
        )
        self.loop_guard = mods.loop_guard()
        self.skill_registry = mods.skill_registry(self.data_dir / "winai_skills.db")
        self.sandbox = mods.sandbox_runner(self.skill_registry)
        self._mods = mods
        self.available = True

    def _require_mods(self) -> _WinAiModules:
        if not self.available or self._mods is None:
            raise RuntimeError("winai_unavailable")
        return self._mods

    def _map_taint(self, taint_name: str) -> Any:
        mods = self._require_mods()
        raw = str(taint_name or "").strip().lower()
        aliases = {
            "trusted_owner": mods.taint_level.TRUSTED_OWNER,
            "user": mods.taint_level.TRUSTED_OWNER,
            "owner": mods.taint_level.TRUSTED_OWNER,
            "trusted": mods.taint_level.TRUSTED_OWNER,
            "internal_memory": mods.taint_level.INTERNAL_MEMORY,
            "memory": mods.taint_level.INTERNAL_MEMORY,
            "internal": mods.taint_level.INTERNAL_MEMORY,
            "untrusted_file": mods.taint_level.UNTRUSTED_FILE,
            "file": mods.taint_level.UNTRUSTED_FILE,
            "pdf": mods.taint_level.UNTRUSTED_FILE,
            "untrusted_web": mods.taint_level.UNTRUSTED_WEB,
            "web": mods.taint_level.UNTRUSTED_WEB,
            "web_dom": mods.taint_level.UNTRUSTED_WEB,
            "untrusted_comms": mods.taint_level.UNTRUSTED_COMMS,
            "comms": mods.taint_level.UNTRUSTED_COMMS,
            "email": mods.taint_level.UNTRUSTED_COMMS,
            "whatsapp": mods.taint_level.UNTRUSTED_COMMS,
        }
        return aliases.get(raw, mods.taint_level.UNTRUSTED_COMMS)

    def _map_side_effect(self, side_effect: str) -> Any:
        mods = self._require_mods()
        return mods.side_effect_class(str(side_effect).strip().lower())

    def _blocked_sinks_for(self, taint: Any) -> list[str]:
        mods = self._require_mods()
        blocked: list[str] = []
        for se in mods.side_effect_class:
            try:
                mods.assert_sink_allowed(taint, se, stepup_verified=False)
            except mods.taint_violation_error:
                blocked.append(str(se.value))
        return blocked

    def is_killed(self) -> bool:
        if not self.available or self.kill_epoch is None:
            return False
        return bool(self.kill_epoch.state().killed)

    def status(self) -> dict[str, Any]:
        """Return exact zero-trust status summary consumed by the unified HUD."""
        tg_locked, tg_configured = _telegram_flags()
        pwa_available = (self.pwa_dir / "index.html").is_file()
        if not self.available or self._mods is None:
            return _offline_status(pwa_available, tg_locked, tg_configured)
        state = self.kill_epoch.state()
        chain_ok, audit_count, _reason = self.audit.verify_integrity()
        skills = self.skill_registry.list_skills()
        approved_n = sum(1 for s in skills if s.status == self._mods.skill_status.APPROVED)
        quarantined_n = sum(1 for s in skills if s.status == self._mods.skill_status.QUARANTINED)
        cooling_n = len(self.loop_guard.snapshot().get("active_cooldowns", {}))
        return {
            "available": True,
            "kill_epoch": int(state.kill_epoch),
            "killed": bool(state.killed),
            "audit_chain_valid": bool(chain_ok),
            "audit_count": int(audit_count),
            "lease_key_id": str(self.leases.key_id),
            "kg_facts_count": len(self.kg.history()),
            "rag_chunks_count": int(self.rag.count()),
            "forged_skills_count": len(skills),
            "approved_skills_count": approved_n,
            "quarantined_skills_count": quarantined_n,
            "loop_guard_cooling": cooling_n,
            "pwa_available": pwa_available,
            "pwa_url": "/pwa/",
            "telegram_locked": tg_locked,
            "telegram_configured": tg_configured,
        }

    def quarantine_text(self, source_kind: str, text: str) -> dict[str, Any]:
        """Run zero-tool IFC quarantine extraction and report taint/flags/blocked sinks."""
        mods = self._require_mods()
        kind = mods.source_kind(str(source_kind).strip().lower())
        try:
            if kind in (mods.source_kind.EMAIL, mods.source_kind.COMMS):
                tainted = self.ifc.extract_email_digest(text, source=kind.value, source_kind=kind)
                summary = str(tainted.value.summary)
            elif kind is mods.source_kind.WEB_DOM:
                tainted = self.ifc.extract_web_summary(text, source=kind.value)
                summary = str(tainted.value.summary)
            else:
                tainted = self.ifc.extract_document_facts(text, source=kind.value, source_kind=kind)
                facts = list(tainted.value.facts[:3])
                summary = " ".join(facts) if facts else str(tainted.value.document_title)
        except mods.quarantine_error as exc:
            flags = list(getattr(exc, "risk_flags", ()))
            self.log_audit(
                "ifc_quarantine",
                f"quarantine:{kind.value}",
                "rejected",
                taint="UNTRUSTED_COMMS",
                details={"flags": flags, "reason": str(exc)},
            )
            return {
                "ok": False,
                "taint": "UNTRUSTED_COMMS",
                "injection_flags": flags,
                "summary": str(exc),
                "blocked_sinks": ["local_write", "external_write", "privileged"],
            }
        flags = list(tainted.value.risk_flags)
        taint_name = str(tainted.taint.name)
        self.log_audit(
            "ifc_quarantine",
            f"quarantine:{kind.value}",
            "quarantined",
            taint=taint_name,
            details={"flags": flags},
        )
        return {
            "ok": True,
            "taint": taint_name,
            "injection_flags": flags,
            "summary": summary,
            "blocked_sinks": self._blocked_sinks_for(tainted.taint),
        }

    def check_sink(
        self,
        taint_name: str,
        side_effect: str,
        *,
        stepup_verified: bool = False,
    ) -> tuple[bool, str]:
        """Fail-closed taint sink guard checking whether taint may flow to side_effect."""
        if not self.available or self._mods is None:
            return True, "winai_unavailable"
        try:
            taint = self._map_taint(taint_name)
            se = self._map_side_effect(side_effect)
        except ValueError as exc:
            return False, f"invalid_sink_check:{exc}"
        try:
            self._mods.assert_sink_allowed(taint, se, stepup_verified=stepup_verified)
        except self._mods.taint_violation_error as exc:
            return False, str(exc)
        return True, "allowed"

    def issue_lease(
        self,
        dag_run_id: str,
        node_id: str,
        tool_name: str,
        args: dict[str, Any],
        side_effect_class: str = "read",
        *,
        ttl_seconds: int = 30,
        max_calls: int = 1,
        taint: str = "TRUSTED_OWNER",
    ) -> Any:
        """Issue an Ed25519 capability lease bound to args_sha256 and current kill_epoch."""
        self._require_mods()
        se = self._map_side_effect(side_effect_class)
        taint_lvl = self._map_taint(taint)
        return self.leases.issue_lease(
            dag_run_id,
            node_id,
            tool_name,
            args,
            se,
            ttl_seconds=ttl_seconds,
            max_calls=max_calls,
            taint=taint_lvl,
        )

    def verify_and_consume_lease(
        self,
        signed_lease: Any,
        *,
        tool_name: str,
        args: dict[str, Any],
        side_effect_class: str = "read",
    ) -> tuple[bool, str]:
        """Verify Ed25519 signature, kill_epoch, expiry, args hash, and consume one call."""
        if not self.available or self.leases is None:
            return False, "winai_unavailable"
        try:
            se = self._map_side_effect(side_effect_class)
        except ValueError:
            return False, "invalid_side_effect"
        result: tuple[bool, str] = self.leases.verify_and_consume(
            signed_lease,
            tool_name=tool_name,
            args=args,
            side_effect_class=se,
        )
        return result

    def log_audit(
        self,
        actor: str,
        action: str,
        outcome: str,
        *,
        taint: str = "TRUSTED_OWNER",
        side_effect: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Append a redacted, SHA-256 hash-chained record to winai_audit.db."""
        if not self.available or self.audit is None:
            return None
        taint_lvl = self._map_taint(taint)
        se = None if side_effect is None else self._map_side_effect(side_effect)
        rec = self.audit.append(
            actor=actor,
            action=action,
            decision=outcome,
            kill_epoch=int(self.kill_epoch.current_epoch),
            taint_level=taint_lvl,
            side_effect_class=se,
            details=details or {},
        )
        return dict(rec.model_dump(mode="json"))

    def verify_audit(self) -> tuple[bool, int, str | None]:
        """Verify full SHA-256 chain continuity across winai_audit.db."""
        if not self.available or self.audit is None:
            return False, 0, "winai_unavailable"
        ok, count_or_seq, reason = self.audit.verify_integrity()
        return bool(ok), int(count_or_seq), reason

    def list_audit(self, limit: int = 30) -> list[dict[str, Any]]:
        """Return the latest scrubbed hash-chained audit entries."""
        if not self.available or self.audit is None:
            return []
        bounded = max(1, min(200, int(limit)))
        _ok, total, _reason = self.audit.verify_integrity()
        after_seq = max(0, int(total) - bounded)
        records = self.audit.list_records(limit=bounded, after_seq=after_seq)
        return [dict(rec.model_dump(mode="json")) for rec in records]

    def bump_kill(self, reason: str, triggered_by: str = "owner") -> dict[str, Any]:
        """Atomically increment kill_epoch for O(1) lease revocation."""
        self._require_mods()
        state = self.kill_epoch.bump(reason, triggered_by=triggered_by)
        self.log_audit(
            triggered_by,
            "kill_switch",
            "killed",
            details={"reason": reason, "kill_epoch": int(state.kill_epoch)},
        )
        return dict(state.model_dump(mode="json"))

    def resume_kill(self, reason: str, triggered_by: str = "owner") -> dict[str, Any]:
        """Clear killed flag while keeping the incremented kill_epoch."""
        self._require_mods()
        state = self.kill_epoch.resume(reason, triggered_by=triggered_by)
        self.log_audit(
            triggered_by,
            "kill_resume",
            "resumed",
            details={"reason": reason, "kill_epoch": int(state.kill_epoch)},
        )
        return dict(state.model_dump(mode="json"))

    def assert_kg_fact(
        self,
        subject: str,
        predicate: str,
        obj: str,
        valid_from: str | None = None,
    ) -> dict[str, Any]:
        """Assert a versioned fact into the bi-temporal knowledge graph."""
        mods = self._require_mods()
        fact = self.kg.assert_fact(
            subject,
            predicate,
            obj,
            valid_from=valid_from or None,
            source_taint=mods.taint_level.TRUSTED_OWNER,
        )
        self.log_audit(
            "owner",
            "kg_assert",
            "ok",
            details={"subject": fact.subject, "predicate": fact.predicate},
        )
        return dict(fact.model_dump(mode="json"))

    def query_kg_as_of(
        self,
        subject: str | None = None,
        predicate: str | None = None,
        valid_at: str | None = None,
        recorded_at: str | None = None,
    ) -> list[dict[str, Any]]:
        """Query facts active at valid_at as recorded by recorded_at."""
        if not self.available or self.kg is None:
            return []
        facts = self.kg.query_as_of(
            subject=(subject or "").strip() or None,
            predicate=(predicate or "").strip() or None,
            valid_at=(valid_at or "").strip() or None,
            recorded_at=(recorded_at or "").strip() or None,
        )
        return [dict(fact.model_dump(mode="json")) for fact in facts]

    def rag_add(
        self,
        chunk_id: str | None,
        text: str,
        source: str = "",
        taint: str = "TRUSTED_OWNER",
    ) -> dict[str, Any]:
        """Index a scrubbed chunk in the CPU-only hybrid FTS5 + cosine vector store."""
        self._require_mods()
        clean_source = source.strip() or "manual"
        taint_lvl = self._map_taint(taint)
        chunk = self.rag.add_chunk(
            clean_source[:64],
            text,
            clean_source,
            taint=taint_lvl,
            chunk_id=(chunk_id or "").strip() or None,
        )
        self.log_audit(
            "owner",
            "rag_add",
            "ok",
            taint=taint_lvl.name,
            details={"chunk_id": chunk.chunk_id, "source": clean_source},
        )
        return dict(chunk.model_dump(mode="json"))

    def rag_search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Run BM25 + cosine vector RRF (k=60) search."""
        if not self.available or self.rag is None:
            return []
        clean_q = query.strip()
        if not clean_q:
            return []
        bounded = max(1, min(50, int(limit)))
        hits = self.rag.search(clean_q, limit=bounded)
        return [dict(hit.model_dump(mode="json")) for hit in hits]

    def list_skills(self) -> list[dict[str, Any]]:
        """List all registered WinAI-OS skill manifests."""
        if not self.available or self.skill_registry is None:
            return []
        return [dict(skill.model_dump(mode="json")) for skill in self.skill_registry.list_skills()]

    def forge_samples(self, approved_by: str = "owner") -> list[dict[str, Any]]:
        """Synthesize, sandbox-validate, and approve the 3 built-in sample skills idempotently."""
        mods = self._require_mods()
        existing = {s.skill_id: s for s in self.skill_registry.list_skills()}
        if all(
            sid in existing and existing[sid].status == mods.skill_status.APPROVED
            for sid in mods.sample_skill_names
        ):
            return [dict(existing[sid].model_dump(mode="json")) for sid in mods.sample_skill_names]
        self.skill_staging_dir.mkdir(parents=True, exist_ok=True)
        forged = mods.forge_sample_skills(
            self.skill_staging_dir,
            self.skill_registry,
            self.sandbox,
            approved_by=approved_by,
        )
        manifests = [dict(pkg.manifest.model_dump(mode="json")) for pkg in forged.values()]
        self.log_audit(
            approved_by,
            "skill_forge_samples",
            "approved",
            details={"skills": [str(m["skill_id"]) for m in manifests]},
        )
        return manifests

    def close(self) -> None:
        """Close all underlying SQLite WAL handles cleanly."""
        for component in (
            self.audit,
            self.leases,
            self.kg,
            self.rag,
            self.skill_registry,
            self.kill_epoch,
        ):
            if component is not None:
                component.close()
