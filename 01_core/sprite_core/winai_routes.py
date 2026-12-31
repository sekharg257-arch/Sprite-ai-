"""FastAPI routes exposing WinAI-OS zero-trust engines on 127.0.0.1:8000."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from sprite_core.bootstrap_runtime import SpriteRuntime


class QuarantineRequest(BaseModel):
    source_kind: str = "comms"
    text: str


class WinAiKillRequest(BaseModel):
    reason: str = "ui_emergency_stop"


class WinAiResumeRequest(BaseModel):
    reason: str


class KgAssertRequest(BaseModel):
    subject: str
    predicate: str
    object: str
    valid_from: str | None = None


class RagAddRequest(BaseModel):
    chunk_id: str | None = None
    text: str
    source: str = ""
    taint: str = "TRUSTED_OWNER"


def _require_winai(rt: SpriteRuntime | None) -> tuple[SpriteRuntime, Any]:
    if rt is None or not getattr(rt, "winai", None) or not rt.winai.available:
        raise HTTPException(status_code=503, detail="WinAI-OS engine unavailable")
    return rt, rt.winai


def _offline_status() -> dict[str, Any]:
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
        "pwa_available": False,
        "pwa_url": "/pwa/",
        "telegram_locked": False,
        "telegram_configured": False,
    }


def _register_core_routes(
    app: FastAPI,
    rt: SpriteRuntime | None,
    require_auth: Callable[..., None],
) -> None:
    @app.get("/api/v1/winai/status")
    async def winai_status() -> dict[str, Any]:
        if rt is None:
            return _offline_status()
        return rt.winai.status()

    @app.get("/api/v1/winai/audit")
    async def winai_audit(limit: int = 30) -> dict[str, Any]:
        if rt is None or not rt.winai.available:
            return {"integrity_ok": False, "count": 0, "entries": []}
        ok, count, _reason = rt.winai.verify_audit()
        entries = rt.winai.list_audit(limit=limit)
        return {"integrity_ok": ok, "count": count, "entries": entries}

    @app.post("/api/v1/winai/quarantine", dependencies=[Depends(require_auth)])
    async def winai_quarantine(req: QuarantineRequest) -> dict[str, Any]:
        _runtime, engine = _require_winai(rt)
        try:
            return dict(engine.quarantine_text(req.source_kind, req.text))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/winai/kill", dependencies=[Depends(require_auth)])
    async def winai_kill(req: WinAiKillRequest) -> dict[str, Any]:
        runtime, engine = _require_winai(rt)
        reason = req.reason.strip() or "ui_emergency_stop"
        state = engine.bump_kill(reason)
        await runtime.router.kill(reason)
        return {"ok": True, "killed": True, "kill_epoch": state["kill_epoch"], "reason": reason}

    @app.post("/api/v1/winai/resume", dependencies=[Depends(require_auth)])
    async def winai_resume(req: WinAiResumeRequest) -> dict[str, Any]:
        runtime, engine = _require_winai(rt)
        reason = req.reason.strip()
        if not reason:
            raise HTTPException(status_code=400, detail="resume reason is required")
        state = engine.resume_kill(reason)
        runtime.router.reset_kill()
        await runtime.router._transition(
            runtime.router.orb_state,
            "session_resumed",
            {"reason": reason, "kill_epoch": state["kill_epoch"]},
        )
        return {"ok": True, "killed": False, "kill_epoch": state["kill_epoch"], "reason": reason}


def _register_knowledge_and_skill_routes(
    app: FastAPI,
    rt: SpriteRuntime | None,
    require_auth: Callable[..., None],
) -> None:
    @app.post("/api/v1/winai/kg", dependencies=[Depends(require_auth)])
    async def winai_kg_assert(req: KgAssertRequest) -> dict[str, Any]:
        _runtime, engine = _require_winai(rt)
        subject, predicate, obj = req.subject.strip(), req.predicate.strip(), req.object.strip()
        if not subject or not predicate or not obj:
            raise HTTPException(status_code=400, detail="subject, predicate, and object are required")
        try:
            fact = engine.assert_kg_fact(subject, predicate, obj, valid_from=req.valid_from)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "fact": fact}

    @app.get("/api/v1/winai/kg")
    async def winai_kg_query(
        subject: str = "",
        predicate: str = "",
        valid_at: str = "",
        recorded_at: str = "",
    ) -> dict[str, Any]:
        if rt is None or not rt.winai.available:
            return {"facts": []}
        try:
            facts = rt.winai.query_kg_as_of(
                subject=subject or None,
                predicate=predicate or None,
                valid_at=valid_at or None,
                recorded_at=recorded_at or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"facts": facts}

    @app.post("/api/v1/winai/rag", dependencies=[Depends(require_auth)])
    async def winai_rag_add(req: RagAddRequest) -> dict[str, Any]:
        _runtime, engine = _require_winai(rt)
        text = req.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="text is required")
        chunk = engine.rag_add(req.chunk_id, text, source=req.source, taint=req.taint)
        return {"ok": True, "chunk_id": chunk["chunk_id"]}

    @app.get("/api/v1/winai/rag")
    async def winai_rag_search(q: str = "", limit: int = 5) -> dict[str, Any]:
        if rt is None or not rt.winai.available:
            return {"hits": []}
        return {"hits": rt.winai.rag_search(q, limit=limit)}

    @app.get("/api/v1/winai/skills")
    async def winai_skills() -> dict[str, Any]:
        if rt is None or not rt.winai.available:
            return {"skills": []}
        return {"skills": rt.winai.list_skills()}

    @app.post("/api/v1/winai/skills/forge-samples", dependencies=[Depends(require_auth)])
    async def winai_forge_samples() -> dict[str, Any]:
        _runtime, engine = _require_winai(rt)
        forged = engine.forge_samples(approved_by="owner")
        return {"ok": True, "forged": forged}


def register_winai_routes(
    app: FastAPI,
    rt: SpriteRuntime | None,
    require_auth: Callable[..., None],
) -> None:
    """Attach WinAI-OS zero-trust API routes to the unified SpriteAssistant FastAPI app."""
    _register_core_routes(app, rt, require_auth)
    _register_knowledge_and_skill_routes(app, rt, require_auth)
