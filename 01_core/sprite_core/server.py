from __future__ import annotations

import hmac
import json
import secrets
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from sprite_core.bootstrap_runtime import SpriteRuntime, bootstrap_runtime
from sprite_core.config import SpriteSettings, load_settings
from sprite_core.media_studio import create_video_pack
from sprite_core.models import ApprovalToken
from sprite_core.policy import redact_secrets
from sprite_core.realtime_voice import bridge_realtime_session
from sprite_core.router import SpriteRouter
from sprite_core.system_tools import check_internet, get_system_telemetry, scan_installed_apps
from sprite_core.v2_routes import register_v2_routes
from sprite_core.vault import build_cloudflare_base_url
from sprite_core.voice_tts import VOICE_MAP, VOICE_PRESETS, neural_tts_available, synthesize_mp3
from sprite_core.winai_routes import register_winai_routes
from sprite_models.ollama_adapter import OllamaAdapter

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


class ChatRequest(BaseModel):
    prompt: str
    system_prompt: str = ""
    adapter: str = "ollama"


class ApproveRequest(BaseModel):
    proposal_id: str
    token: ApprovalToken


class RejectRequest(BaseModel):
    proposal_id: str


class KillRequest(BaseModel):
    reason: str = "ui_emergency_stop"


class MemoryCreateRequest(BaseModel):
    category: str = "note"
    key: str
    value: str


class SettingsUpdateRequest(BaseModel):
    active_model: str | None = None
    routing_mode: str | None = None
    repo_mode: str | None = None
    max_active_skills: int | None = None
    num_ctx: int | None = None
    pinned_repos: list[str] | None = None
    voice_preset: str | None = None


class RepoPinRequest(BaseModel):
    repo: str
    pinned: bool


class EngineToggleRequest(BaseModel):
    repo: str
    enabled: bool


class EngineProbeRequest(BaseModel):
    repo: str


class EngineSearchRequest(BaseModel):
    repo: str
    query: str
    max_hits: int = 8


class SelfDevDraftRequest(BaseModel):
    path: str
    goal: str


class SelfDevApplyRequest(BaseModel):
    draft_id: str
    approved: bool = False
    run_verify: bool = True


class SelfDevRollbackRequest(BaseModel):
    draft_id: str | None = None


class SelfDevSearchRequest(BaseModel):
    query: str


class SelfHealConfigRequest(BaseModel):
    auto_runtime_heal: bool | None = None
    auto_apply_code_patches: bool | None = None
    vision_diagnostics: bool | None = None
    max_attempts_per_hour: int | None = None


class SelfHealDiagnoseRequest(BaseModel):
    question: str = ""
    use_vision: bool = True


class TtsRequest(BaseModel):
    text: str
    lang: str = "en-IN"
    voice: str = ""


class ApiKeyRequest(BaseModel):
    key_name: str
    value: str


class RepoIngestRequest(BaseModel):
    url: str


class RepoFtsSearchRequest(BaseModel):
    query: str
    repo: str | None = None
    limit: int = 10


class StudioCreateRequest(BaseModel):
    topic: str
    script: str = ""
    platform: str = "youtube_shorts"
    lang: str = "en-IN"
    voice: str = "en-IN"


def create_app(
    settings: SpriteSettings | None = None,
    router: SpriteRouter | None = None,
    session_token: str | None = None,
    runtime: SpriteRuntime | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    rt = runtime if runtime is not None else (bootstrap_runtime(cfg) if router is None else None)
    core = router if router is not None else (rt.router if rt is not None else SpriteRouter(cfg))
    auth_token = session_token or secrets.token_urlsafe(24)

    app = FastAPI(title="SpriteAssistant Core", version="0.2.0")
    from sprite_core.local_only import LocalOnly

    app.add_middleware(LocalOnly)
    app.state.settings = cfg
    app.state.router = core
    app.state.runtime = rt
    app.state.session_token = auth_token

    def require_auth(authorization: str | None = Header(default=None)) -> None:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing Bearer session token")
        provided = authorization.split(" ", 1)[1].strip()
        if not hmac.compare_digest(provided, auth_token):
            raise HTTPException(status_code=403, detail="Invalid session token")

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        incident = rt.self_heal.record_incident(exc, context=f"http:{request.url.path}") if rt is not None else None
        return JSONResponse(
            status_code=500,
            content={
                "ok": False,
                "error": redact_secrets(str(exc)[:220]),
                "self_heal_sig": incident.get("sig") if incident else None,
            },
        )

    @app.get("/api/v1/session")
    async def loopback_session(request: Request) -> dict[str, Any]:
        host = request.client.host if request.client else ""
        if host not in _LOOPBACK_HOSTS:
            raise HTTPException(status_code=403, detail="Loopback access only")
        return {"token": auth_token, "bind_host": cfg.bind_host}

    @app.get("/api/v1/health")
    async def health() -> dict[str, Any]:
        ollama_ok = False
        available_models: list[str] = []
        cloud_models: list[str] = []
        if core.registries.models.contains("ollama"):
            adapter = core.registries.models.get("ollama")
            if isinstance(adapter, OllamaAdapter):
                h = await adapter.health()
                ollama_ok = bool(h.get("ok"))
                available_models = list(h.get("models", []))
        if rt is not None:
            for _adapter, cname in rt.brain._configured_cloud_adapters():
                cloud_models.append(f"cloud:{cname}")
        combined_models = ["auto", *cloud_models, *available_models] if (cloud_models or available_models) else ["auto"]
        return {
            "ok": True,
            "hardware_tier": cfg.hardware_tier,
            "bind_host": cfg.bind_host,
            "orb_state": core.orb_state.value,
            "models": core.registries.models.names(),
            "ollama_ok": ollama_ok,
            "available_models": combined_models,
            "cloud_models": cloud_models,
            "active_model": rt.brain.active_model if rt else "qwen3.5:2b",
            "routing_mode": rt.brain.routing_mode if rt else "offline",
            "repo_mode": rt.brain.repo_mode if rt else "all",
            "max_active_skills": rt.brain.max_active_skills if rt else 8,
            "num_ctx": rt.brain.num_ctx if rt else 2048,
            "pinned_repos": list(rt.brain.pinned_repos) if rt else [],
            "repos_count": len(rt.repo_updater.list_ingested()) if rt else 0,
            "engines_summary": rt.engines.summary_counts() if rt else {},
            "online": check_internet(timeout_s=0.6) if rt else False,
            "skills_count": rt.skill_loader.total_count() if rt else 0,
            "facts_count": len(rt.memory.search_facts("", user_id="owner", limit=50)) if rt else 0,
            "pending_approvals": len(core.pending_proposals()),
            "killed": core._cancel_flag.is_set(),
            "neural_tts": neural_tts_available(),
            "realtime_providers": {
                "gemini": bool(rt.vault.get_secret("GEMINI_API_KEY")) if rt else False,
                "openai": bool(rt.vault.get_secret("OPENAI_API_KEY")) if rt else False,
            },
            "voices": VOICE_MAP,
            "voice_preset": rt.brain.voice_preset if rt else "neerja_aoede",
            "voice_presets": VOICE_PRESETS,
            "hot_load_unsigned_code": cfg.policy.allow_hot_load_unsigned_code,
        }

    @app.get("/api/v1/telemetry")
    async def telemetry() -> dict[str, Any]:
        return get_system_telemetry(probe_network=True)

    @app.get("/api/v1/skills")
    async def list_skills() -> dict[str, Any]:
        skills = rt.skill_loader.all_skills() if rt else []
        return {"skills": skills, "total": len(skills)}

    @app.get("/api/v1/memory")
    async def list_memory(q: str = "") -> dict[str, Any]:
        facts = rt.memory.search_facts(q, user_id="owner", limit=40) if rt else []
        return {"facts": facts}

    @app.post("/api/v1/memory", dependencies=[Depends(require_auth)])
    async def add_memory(req: MemoryCreateRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Persistent memory unavailable")
        saved = rt.memory.remember_fact("owner", req.category, req.key, req.value)
        return {"ok": True, "fact": saved}

    @app.delete("/api/v1/memory/{category}/{key}", dependencies=[Depends(require_auth)])
    async def delete_memory(category: str, key: str) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Persistent memory unavailable")
        removed = rt.memory.forget_fact("owner", category, key)
        return {"ok": removed}

    @app.get("/api/v1/audit")
    async def list_audit() -> dict[str, Any]:
        events = [e.model_dump(mode="json") for e in core.events.recent(30)]
        db_audit = rt.memory.recent_audit(30) if rt else []
        return {"events": events, "audit": db_audit}

    @app.get("/api/v1/apps")
    async def list_apps(q: str = "") -> dict[str, Any]:
        apps = scan_installed_apps(limit=120)
        low = q.strip().lower()
        names = sorted(k for k in apps if not low or low in k)
        return {"apps": names[:60], "total": len(apps)}

    @app.post("/api/v1/settings", dependencies=[Depends(require_auth)])
    async def update_settings(req: SettingsUpdateRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Runtime settings unavailable")
        try:
            if req.active_model:
                rt.brain.set_model(req.active_model)
            if req.routing_mode:
                rt.brain.set_mode(req.routing_mode)
            if req.repo_mode:
                rt.brain.set_repo_mode(req.repo_mode)
            if req.max_active_skills is not None:
                rt.brain.set_max_active_skills(req.max_active_skills)
            if req.num_ctx is not None:
                rt.brain.set_num_ctx(req.num_ctx)
            if req.pinned_repos is not None:
                rt.brain.set_pinned_repos(req.pinned_repos)
            if req.voice_preset:
                rt.brain.set_voice_preset(req.voice_preset)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **rt.brain.settings_snapshot()}

    @app.post("/api/v1/repos/pin", dependencies=[Depends(require_auth)])
    async def pin_repo(req: RepoPinRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Runtime settings unavailable")
        pins = rt.brain.toggle_pin_repo(req.repo, pinned=req.pinned)
        return {"ok": True, "pinned_repos": pins}

    @app.get("/api/v1/engines")
    async def list_engines() -> dict[str, Any]:
        if rt is None:
            return {"engines": [], "summary": {}}
        return {"engines": rt.engines.list_engines(), "summary": rt.engines.summary_counts()}

    @app.post("/api/v1/engines/toggle", dependencies=[Depends(require_auth)])
    async def toggle_engine(req: EngineToggleRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Engine registry unavailable")
        return rt.engines.set_enabled(req.repo, req.enabled)

    @app.post("/api/v1/engines/probe", dependencies=[Depends(require_auth)])
    async def probe_engine(req: EngineProbeRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Engine registry unavailable")
        return rt.engines.probe_engine(req.repo)

    @app.post("/api/v1/engines/search", dependencies=[Depends(require_auth)])
    async def search_engine_repo(req: EngineSearchRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Engine registry unavailable")
        return rt.engines.search_repo_files(req.repo, req.query, max_hits=req.max_hits)

    @app.get("/api/v1/self-dev/files")
    async def self_dev_files(q: str = "") -> dict[str, Any]:
        if rt is None:
            return {"files": []}
        return {"files": rt.self_dev.list_editable_files(query=q, limit=120)}

    @app.get("/api/v1/self-dev/history")
    async def self_dev_history() -> dict[str, Any]:
        if rt is None:
            return {"history": []}
        return {"history": rt.self_dev.list_history(), "pending": list(rt.self_dev.pending_drafts.values())}

    @app.get("/api/v1/self-dev/read")
    async def self_dev_read(path: str) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Self-Dev agent unavailable")
        try:
            return rt.self_dev.read_project_file(path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/self-dev/search", dependencies=[Depends(require_auth)])
    async def self_dev_search(req: SelfDevSearchRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Self-Dev agent unavailable")
        return rt.self_dev.search_project_code(req.query)

    @app.post("/api/v1/self-dev/draft", dependencies=[Depends(require_auth)])
    async def self_dev_draft(req: SelfDevDraftRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Self-Dev agent unavailable")
        adapter, adapter_name = rt.brain._pick_adapter(req.goal)
        mkw: dict[str, Any] = {"model": rt.brain._local_ollama_model(), "num_ctx": max(rt.brain.num_ctx, 4096)} if adapter_name == "ollama" else {}
        fb_adapter: Any | None = None
        fb_kwargs: dict[str, Any] | None = None
        if adapter_name != "ollama" and rt.router.registries.models.contains("ollama"):
            fb_adapter = rt.router.registries.models.get("ollama")
            fb_kwargs = {"model": rt.brain._local_ollama_model(), "num_ctx": max(rt.brain.num_ctx, 4096)}
        try:
            return await rt.self_dev.draft_patch_with_model(
                req.path,
                req.goal,
                adapter,
                model_kwargs=mkw,
                fallback_adapter=fb_adapter,
                fallback_kwargs=fb_kwargs,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            return {"ok": False, "error": f"draft_failed:{redact_secrets(str(exc)[:260])}"}

    @app.post("/api/v1/self-dev/apply", dependencies=[Depends(require_auth)])
    async def self_dev_apply(req: SelfDevApplyRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Self-Dev agent unavailable")
        if not req.approved:
            raise HTTPException(status_code=400, detail="Explicit approval (approved=true) is required before writing files")
        try:
            return rt.self_dev.apply_draft(req.draft_id, run_verify=req.run_verify)
        except Exception as exc:
            return {"ok": False, "error": f"apply_failed:{redact_secrets(str(exc)[:260])}"}

    @app.post("/api/v1/self-dev/rollback", dependencies=[Depends(require_auth)])
    async def self_dev_rollback(req: SelfDevRollbackRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Self-Dev agent unavailable")
        try:
            return rt.self_dev.rollback_edit(req.draft_id)
        except Exception as exc:
            return {"ok": False, "error": f"rollback_failed:{redact_secrets(str(exc)[:260])}"}

    @app.get("/api/v1/self-heal/status")
    async def self_heal_status() -> dict[str, Any]:
        if rt is None:
            return {"ok": False, "error": "runtime_unavailable"}
        return rt.self_heal.status()

    @app.get("/api/v1/self-heal/history")
    async def self_heal_history(limit: int = 20) -> dict[str, Any]:
        if rt is None:
            return {"ok": False, "history": []}
        return {"ok": True, "history": rt.self_heal.history(limit=limit)}

    @app.post("/api/v1/self-heal/config", dependencies=[Depends(require_auth)])
    async def self_heal_config(req: SelfHealConfigRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Self-Heal engine unavailable")
        return rt.self_heal.configure(
            auto_runtime_heal=req.auto_runtime_heal,
            auto_apply_code_patches=req.auto_apply_code_patches,
            vision_diagnostics=req.vision_diagnostics,
            max_attempts_per_hour=req.max_attempts_per_hour,
        )

    @app.post("/api/v1/self-heal/diagnose", dependencies=[Depends(require_auth)])
    async def self_heal_diagnose(req: SelfHealDiagnoseRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Self-Heal engine unavailable")
        rec = await rt.self_heal.recover_runtime(req.question or "ollama health check", context="api_diagnose")
        vis = await rt.self_heal.diagnose_with_vision(req.question) if req.use_vision else {"ok": False, "skipped": "disabled"}
        refs = rt.self_heal.search_healing_references("Diagnostic", req.question or "error handling")
        return {"ok": True, "runtime": rec, "vision": vis, "references": refs}

    @app.get("/api/v1/keys")
    async def list_keys() -> dict[str, Any]:
        return {"keys": rt.vault.status_summary() if rt else []}

    @app.post("/api/v1/keys", dependencies=[Depends(require_auth)])
    async def save_key(req: ApiKeyRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Vault unavailable")
        try:
            if req.key_name.strip().upper() == "CLOUDFLARE_ACCOUNT_ID":
                build_cloudflare_base_url(req.value)
            saved = rt.vault.set_secret(req.key_name, req.value)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **saved}

    @app.delete("/api/v1/keys/{key_name}", dependencies=[Depends(require_auth)])
    async def delete_key(key_name: str) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Vault unavailable")
        try:
            removed = rt.vault.delete_secret(key_name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": removed, "key_name": key_name.upper()}

    @app.get("/api/v1/repos")
    async def list_repos() -> dict[str, Any]:
        return {"repos": rt.repo_updater.list_ingested() if rt else []}

    @app.post("/api/v1/repos/ingest", dependencies=[Depends(require_auth)])
    async def ingest_repo(req: RepoIngestRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Repo updater unavailable")
        try:
            out = rt.repo_updater.ingest_or_update(req.url, rt.memory.conn)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return out

    @app.post("/api/v1/repos/update-all", dependencies=[Depends(require_auth)])
    async def update_all_repos() -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Repo updater unavailable")
        return rt.repo_updater.update_all(rt.memory.conn)

    @app.post("/api/v1/repos/sync-existing", dependencies=[Depends(require_auth)])
    async def sync_existing_repos() -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Repo updater unavailable")
        return rt.repo_updater.sync_vendor_dir(rt.memory.conn)

    @app.get("/api/v1/repos/fts-stats")
    async def repos_fts_stats() -> dict[str, Any]:
        if rt is None:
            return {"ok": False, "error": "runtime_unavailable"}
        return rt.repo_index.stats()

    @app.post("/api/v1/repos/fts-search")
    async def repos_fts_search(req: RepoFtsSearchRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Repo FTS index unavailable")
        return rt.repo_index.search(req.query, repo=req.repo, limit=req.limit)

    @app.post("/api/v1/repos/fts-rebuild", dependencies=[Depends(require_auth)])
    async def repos_fts_rebuild() -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Repo FTS index unavailable")
        return rt.repo_index.build()

    @app.post("/api/v1/studio/create", dependencies=[Depends(require_auth)])
    async def studio_create(req: StudioCreateRequest) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Creator Studio unavailable")
        script = req.script.strip() or (
            f"Here is a quick breakdown of {req.topic}. "
            "Follow for more practical builds and smart AI workflows. "
            "Try this out today and share what you build."
        )
        return await create_video_pack(
            req.topic,
            script,
            rt.data_dir / "media",
            platform=req.platform,
            lang=req.lang,
            voice=req.voice,
        )

    @app.post("/api/v1/tts")
    async def tts(req: TtsRequest) -> Response:
        if not neural_tts_available():
            raise HTTPException(status_code=503, detail="neural_tts_unavailable")
        try:
            audio = await synthesize_mp3(req.text, lang=req.lang, voice=req.voice)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=redact_secrets(str(exc))) from exc
        if not audio:
            raise HTTPException(status_code=400, detail="empty_tts_text")
        return Response(content=audio, media_type="audio/mpeg")

    @app.post("/api/v1/chat", dependencies=[Depends(require_auth)])
    async def chat(req: ChatRequest) -> dict[str, Any]:
        if req.adapter != "ollama" or rt is None:
            if not core.registries.models.contains(req.adapter):
                raise HTTPException(status_code=404, detail=f"Model adapter '{req.adapter}' not found")
            adapter = core.registries.models.get(req.adapter)
            return await core.chat(req.prompt, model_adapter=adapter, system_prompt=req.system_prompt)
        return await rt.brain.respond(req.prompt)

    @app.post("/api/v1/approve", dependencies=[Depends(require_auth)])
    async def approve(req: ApproveRequest) -> dict[str, Any]:
        pending = {p.proposal_id: p for p in core.pending_proposals()}
        if req.proposal_id not in pending:
            raise HTTPException(status_code=404, detail="Pending proposal not found")
        prop = pending[req.proposal_id]
        out = await core.execute_proposal(prop, req.token)
        if rt is not None:
            rt.memory.log_audit(
                prop.tool_name,
                int(prop.risk_tier),
                str(out.get("status", "unknown")),
                proposal_id=prop.proposal_id,
                args_sha256=prop.args_sha256(),
                result=redact_secrets(str(out.get("result") or out.get("reason") or out.get("error") or "")),
            )
        return out

    @app.post("/api/v1/reject", dependencies=[Depends(require_auth)])
    async def reject(req: RejectRequest) -> dict[str, Any]:
        removed = core._pending_proposals.pop(req.proposal_id, None)
        if removed is None:
            raise HTTPException(status_code=404, detail="Pending proposal not found")
        if rt is not None:
            rt.memory.log_audit(removed.tool_name, int(removed.risk_tier), "rejected", proposal_id=removed.proposal_id)
        return {"ok": True, "rejected": req.proposal_id}

    @app.post("/api/v1/kill", dependencies=[Depends(require_auth)])
    async def kill(req: KillRequest) -> dict[str, Any]:
        return await core.kill(req.reason)

    @app.post("/api/v1/resume", dependencies=[Depends(require_auth)])
    async def resume() -> dict[str, Any]:
        core.reset_kill()
        await core._transition(core.orb_state, "session_resumed", {"reason": "user_resume"})
        return {"ok": True, "killed": False}

    @app.get("/api/v1/gestures")
    async def gestures_status() -> dict[str, Any]:
        if rt is None:
            return {"ok": False, "running": False, "error": "runtime_unavailable"}
        return rt.gestures.status()

    @app.post("/api/v1/gestures/start", dependencies=[Depends(require_auth)])
    async def gestures_start() -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Runtime unavailable")
        return rt.gestures.start(show_window=True)

    @app.post("/api/v1/gestures/stop", dependencies=[Depends(require_auth)])
    async def gestures_stop() -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Runtime unavailable")
        return rt.gestures.stop()

    @app.get("/api/v1/twring/status")
    async def twring_status() -> dict[str, Any]:
        if rt is None:
            return {"ok": False, "error": "runtime_unavailable"}
        return rt.twring.status()

    @app.post("/api/v1/twring/ring", dependencies=[Depends(require_auth)])
    async def twring_ring(req: dict[str, Any]) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Runtime unavailable")
        return await rt.twring.ring_owner(str(req.get("reason", "")), wait=bool(req.get("wait", False)))

    @app.post("/api/v1/twring/message", dependencies=[Depends(require_auth)])
    async def twring_message(req: dict[str, Any]) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Runtime unavailable")
        raw_files = req.get("files")
        files = [str(f) for f in raw_files] if isinstance(raw_files, list) else []
        return rt.twring.message_owner(str(req.get("text", "")), files=files)

    @app.get("/api/v1/twring/replies")
    async def twring_replies(mark_read: bool = True) -> dict[str, Any]:
        if rt is None:
            return {"ok": False, "error": "runtime_unavailable"}
        return await rt.twring.check_replies(mark_read=mark_read)

    @app.post("/api/v1/twring/words", dependencies=[Depends(require_auth)])
    async def twring_words(req: dict[str, Any]) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Runtime unavailable")
        raw = req.get("words")
        words = [str(w) for w in raw] if isinstance(raw, list) else []
        return rt.twring.add_words(words)

    @app.post("/api/v1/twring/dnd", dependencies=[Depends(require_auth)])
    async def twring_dnd(req: dict[str, Any]) -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Runtime unavailable")
        return rt.twring.set_dnd(bool(req.get("enabled", True)))

    @app.get("/api/v1/twring/requests")
    async def twring_requests(include_done: bool = False) -> dict[str, Any]:
        if rt is None:
            return {"ok": False, "error": "runtime_unavailable"}
        return rt.twring.list_call_requests(include_done=include_done)

    @app.post("/api/v1/twring/remote/probe", dependencies=[Depends(require_auth)])
    async def twring_remote_probe() -> dict[str, Any]:
        if rt is None:
            raise HTTPException(status_code=503, detail="Runtime unavailable")
        return await rt.twring.probe_remote()

    @app.get("/api/v1/proposals", dependencies=[Depends(require_auth)])
    async def proposals() -> dict[str, Any]:
        return {"proposals": [p.model_dump(mode="json") for p in core.pending_proposals()]}

    @app.get("/api/v1/events")
    async def sse_events() -> EventSourceResponse:
        async def _gen():
            async for ev in core.events.stream():
                yield {"event": ev.event_type, "data": json.dumps(ev.model_dump(mode="json"))}

        return EventSourceResponse(_gen())

    @app.websocket("/ws/hud")
    async def ws_hud(ws: WebSocket) -> None:
        await ws.accept()
        q = core.events.subscribe()
        try:
            while True:
                ev = await q.get()
                await ws.send_text(json.dumps(ev.model_dump(mode="json")))
        except WebSocketDisconnect:
            pass
        finally:
            core.events.unsubscribe(q)

    @app.websocket("/ws/realtime")
    async def ws_realtime(ws: WebSocket, provider: str = "gemini", voice: str = "") -> None:
        host = ws.client.host if ws.client else ""
        if host not in _LOOPBACK_HOSTS:
            await ws.close(code=1008)
            return
        await ws.accept()
        if rt is None:
            await ws.send_text(json.dumps({"type": "error", "message": "Vault unavailable"}))
            await ws.close()
            return
        key_name = "GEMINI_API_KEY" if provider.lower() == "gemini" else "OPENAI_API_KEY"
        secret = rt.vault.get_secret(key_name)
        if not secret:
            await ws.send_text(
                json.dumps({"type": "error", "message": f"Save a valid {key_name} in the Keys & UI tab first."})
            )
            await ws.close()
            return
        async def _realtime_tool_exec(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "search_local_repos":
                return rt.engines.search_repo_files(str(args.get("repo", "")), str(args.get("query", "")), max_hits=5)
            if name == "run_sprite_command":
                cmd = str(args.get("command", "")).strip()
                fast = await rt.brain._try_fast_path(cmd)
                if fast is not None:
                    return {
                        "ok": True,
                        "reply": redact_secrets(str(fast.get("reply", ""))),
                        "tool": fast.get("tool"),
                        "theme_change": fast.get("theme_change"),
                        "voice_change": fast.get("voice_change"),
                        "requires_approval": bool(fast.get("pending_proposal")),
                    }
                return {"ok": False, "reply": f"No direct desktop tool matched '{cmd}'."}
            return {"ok": False, "error": f"unknown_tool:{name}"}

        await bridge_realtime_session(
            ws,
            provider=provider,
            api_key=secret,
            voice=voice,
            tool_executor=_realtime_tool_exec,
        )

    register_v2_routes(app, rt, require_auth)
    register_winai_routes(app, rt, require_auth)

    if rt is not None and rt.winai.pwa_dir.is_dir():
        app.mount("/pwa", StaticFiles(directory=str(rt.winai.pwa_dir), html=True), name="winai-pwa")

    # Serve built Spider-Protocol Orb HUD directly on 127.0.0.1:8000 when dist/ exists
    if rt is not None and (rt.hud_dist_dir / "index.html").is_file():
        assets_dir = rt.hud_dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="hud-assets")

        @app.get("/")
        async def hud_index() -> FileResponse:
            return FileResponse(str(rt.hud_dist_dir / "index.html"))

    return app
