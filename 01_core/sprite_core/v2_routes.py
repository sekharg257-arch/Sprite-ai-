"""Agent OS v2 FastAPI routes: temporal memory, local backups, job queue, and bots."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from sprite_core.backup import create_backup, list_backups
from sprite_core.bootstrap_runtime import SpriteRuntime
from sprite_core.brain_v2_paths import extract_decision_query, resolve_backup_dir


class DecisionCreateRequest(BaseModel):
    topic: str
    decision: str
    rationale: str = ""
    tags: str = ""


class JobCreateRequest(BaseModel):
    title: str
    goal: str
    bot_id: str = "planner"


class BotRunRequest(BaseModel):
    prompt: str
    enqueue: bool = False


def _require_runtime(rt: SpriteRuntime | None) -> SpriteRuntime:
    if rt is None:
        raise HTTPException(status_code=503, detail="Runtime unavailable")
    return rt


def _register_decision_routes(
    app: FastAPI,
    rt: SpriteRuntime | None,
    require_auth: Callable[..., None],
) -> None:
    @app.get("/api/v1/memory/decisions")
    async def list_decisions(
        q: str = "",
        since: str = "",
        until: str = "",
        limit: int = 30,
    ) -> dict[str, Any]:
        if rt is None:
            return {"decisions": []}
        since_iso = since.strip() or None
        until_iso = until.strip() or None
        search_q = q.strip()
        if not since_iso and not until_iso and search_q:
            parsed_q, auto_since, auto_until, label = extract_decision_query(search_q)
            if label:
                search_q, since_iso, until_iso = parsed_q, auto_since, auto_until
        rows = rt.memory.search_decisions(
            query=search_q, user_id="owner", since_iso=since_iso, until_iso=until_iso, limit=limit,
        )
        return {"decisions": rows}

    @app.post("/api/v1/memory/decisions", dependencies=[Depends(require_auth)])
    async def create_decision(req: DecisionCreateRequest) -> dict[str, Any]:
        runtime = _require_runtime(rt)
        topic, decision = req.topic.strip(), req.decision.strip()
        if not topic or not decision:
            raise HTTPException(status_code=400, detail="topic and decision are required")
        saved = runtime.memory.record_decision("owner", topic, decision, rationale=req.rationale, tags=req.tags)
        return {"ok": True, "decision": saved}


def _register_episode_and_backup_routes(
    app: FastAPI,
    rt: SpriteRuntime | None,
    require_auth: Callable[..., None],
) -> None:
    @app.get("/api/v1/memory/episodes")
    async def list_episodes(q: str = "", days: int = 7, limit: int = 30) -> dict[str, Any]:
        if rt is None:
            return {"episodes": [], "timeline": []}
        window = max(1, min(365, int(days)))
        since_iso = (datetime.now(UTC) - timedelta(days=window)).isoformat()
        episodes = rt.memory.search_episodes(query=q.strip(), user_id="owner", since_iso=since_iso, limit=limit)
        timeline = rt.memory.timeline(days=window, user_id="owner", limit=limit)
        return {"episodes": episodes, "timeline": timeline}

    @app.post("/api/v1/backup/create", dependencies=[Depends(require_auth)])
    async def backup_create() -> dict[str, Any]:
        runtime = _require_runtime(rt)
        return create_backup(resolve_backup_dir(runtime.memory, fallback=runtime.data_dir))

    @app.get("/api/v1/backup/list")
    async def backup_list() -> dict[str, Any]:
        if rt is None:
            return {"backups": []}
        target = resolve_backup_dir(rt.memory, fallback=rt.data_dir)
        return {"backups": [{**entry, "backup_path": entry["path"]} for entry in list_backups(target)]}


def _register_job_routes(
    app: FastAPI,
    rt: SpriteRuntime | None,
    require_auth: Callable[..., None],
) -> None:
    @app.get("/api/v1/jobs")
    async def list_jobs(limit: int = 30) -> dict[str, Any]:
        if rt is None:
            return {"jobs": [], "active_job_id": None, "concurrency": 1}
        return rt.job_queue.snapshot(limit=limit)

    @app.post("/api/v1/jobs", dependencies=[Depends(require_auth)])
    async def create_job(req: JobCreateRequest) -> dict[str, Any]:
        runtime = _require_runtime(rt)
        bot_id = req.bot_id.strip().lower() or "planner"
        if runtime.bots.get(bot_id) is None:
            raise HTTPException(status_code=404, detail=f"Unknown bot '{bot_id}'")
        try:
            job = runtime.job_queue.enqueue(req.title, req.goal, bot_id=bot_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "job": job}

    @app.post("/api/v1/jobs/{job_id}/cancel", dependencies=[Depends(require_auth)])
    async def cancel_job(job_id: str) -> dict[str, Any]:
        runtime = _require_runtime(rt)
        try:
            job = runtime.job_queue.cancel(job_id, reason="api_cancel")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found") from exc
        return {"ok": True, "job": job}

    @app.post("/api/v1/jobs/{job_id}/resume", dependencies=[Depends(require_auth)])
    async def resume_job(job_id: str) -> dict[str, Any]:
        runtime = _require_runtime(rt)
        try:
            job = runtime.job_queue.resume(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "job": job}


def _register_bot_routes(
    app: FastAPI,
    rt: SpriteRuntime | None,
    require_auth: Callable[..., None],
) -> None:
    @app.get("/api/v1/bots")
    async def list_bots() -> dict[str, Any]:
        if rt is None:
            return {"bots": []}
        return {"bots": rt.bots.list_bots()}

    @app.post("/api/v1/bots/{bot_id}/run", dependencies=[Depends(require_auth)])
    async def run_bot(bot_id: str, req: BotRunRequest) -> dict[str, Any]:
        runtime = _require_runtime(rt)
        try:
            return await runtime.brain.run_bot(bot_id, req.prompt, enqueue=req.enqueue)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Unknown bot '{bot_id}'") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


def register_v2_routes(
    app: FastAPI,
    rt: SpriteRuntime | None,
    require_auth: Callable[..., None],
) -> None:
    """Attach Agent OS v2 memory, backup, job queue, and bot endpoints to app."""
    _register_decision_routes(app, rt, require_auth)
    _register_episode_and_backup_routes(app, rt, require_auth)
    _register_job_routes(app, rt, require_auth)
    _register_bot_routes(app, rt, require_auth)
