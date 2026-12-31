"""FastAPI localhost-only control plane for WinAI-OS daemon (Milestone 1)."""

from __future__ import annotations

import hmac
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from common.schemas import HeartbeatPayload, KillState, SideEffectClass, TaintLevel
from common.telemetry import AuditStore
from common.vault import SecretBroker, SecretScrubber
from watchdog.supervisor import HeartbeatMonitor, KillSwitchEpoch

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _extract_host_without_port(raw_host: str) -> str:
    value = raw_host.strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else ""
    return value.split(":", 1)[0]


def _is_allowed_origin(origin: str, allowed_hosts: frozenset[str]) -> bool:
    parsed = urlsplit(origin)
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return host in allowed_hosts


def _bearer_matches(auth_header: str | None, expected_token: str) -> bool:
    if not auth_header:
        return False
    prefix = "Bearer "
    if not auth_header.startswith(prefix):
        return False
    supplied = auth_header[len(prefix) :].strip()
    if not supplied:
        return False
    return hmac.compare_digest(supplied, expected_token)


@dataclass(frozen=True)
class DaemonSettings:
    """Configuration for the loopback-bound WinAI-OS control plane."""

    db_path: Path
    kill_state_path: Path
    host: str = "127.0.0.1"
    port: int = 8765
    deadman_timeout_seconds: float = 5.0
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")
    allowed_client_hosts: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")
    session_token: str | None = None

    def __post_init__(self) -> None:
        if self.host.lower() not in _LOOPBACK_HOSTS:
            raise ValueError(f"daemon host must be loopback-only, got {self.host!r}")


class KillRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(default="owner_requested", min_length=1, max_length=256)
    triggered_by: str = Field(default="owner", min_length=1, max_length=64)


class ResumeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(min_length=1, max_length=256)
    triggered_by: str = Field(default="owner", min_length=1, max_length=64)

    @field_validator("reason")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("resume reason must not be blank")
        return clean


@dataclass
class DaemonState:
    """Live runtime dependencies owned by the FastAPI daemon application."""

    settings: DaemonSettings
    scrubber: SecretScrubber
    broker: SecretBroker
    audit: AuditStore
    kill_epoch: KillSwitchEpoch
    heartbeat_monitor: HeartbeatMonitor
    session_token: str
    revocation_hooks: list[Callable[[KillState], None]] = field(default_factory=list)
    ws_clients: set[WebSocket] = field(default_factory=set)

    def add_revocation_hook(self, hook: Callable[[KillState], None]) -> None:
        self.revocation_hooks.append(hook)

    def verify_bearer(self, auth_header: str | None) -> bool:
        return _bearer_matches(auth_header, self.session_token)

    async def broadcast_event(self, event: dict[str, Any]) -> None:
        clean: dict[str, Any] = self.scrubber.scrub_obj(event)
        dead: list[WebSocket] = []
        for ws in tuple(self.ws_clients):
            try:
                await ws.send_json(clean)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)

    def close(self) -> None:
        self.audit.close()
        self.kill_epoch.close()


class LocalOnlyMiddleware(BaseHTTPMiddleware):
    """Rejects requests whose Host or Origin headers leave the loopback boundary."""

    def __init__(self, app: Any, allowed_hosts: frozenset[str]) -> None:
        super().__init__(app)
        self._allowed_hosts = allowed_hosts

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        host = _extract_host_without_port(request.headers.get("host", ""))
        if host not in self._allowed_hosts:
            return JSONResponse(status_code=403, content={"detail": "forbidden host header"})
        origin = request.headers.get("origin")
        if origin is not None and not _is_allowed_origin(origin, self._allowed_hosts):
            return JSONResponse(status_code=403, content={"detail": "forbidden origin header"})
        return await call_next(request)


def _build_state(
    settings: DaemonSettings,
    broker: SecretBroker | None,
    revocation_hook: Callable[[KillState], None] | None,
) -> DaemonState:
    active_broker = broker if broker is not None else SecretBroker()
    scrubber = active_broker.scrubber
    session_token = settings.session_token or secrets.token_urlsafe(32)
    scrubber.register(session_token)
    audit = AuditStore(settings.db_path, scrubber=scrubber)
    kill_epoch = KillSwitchEpoch(state_file=settings.kill_state_path, db_path=settings.db_path)
    monitor = HeartbeatMonitor(deadman_timeout_seconds=settings.deadman_timeout_seconds)
    state = DaemonState(
        settings=settings,
        scrubber=scrubber,
        broker=active_broker,
        audit=audit,
        kill_epoch=kill_epoch,
        heartbeat_monitor=monitor,
        session_token=session_token,
    )
    if revocation_hook is not None:
        state.add_revocation_hook(revocation_hook)
    return state


def _make_bearer_dependency(state: DaemonState) -> Callable[..., None]:
    def require_bearer(authorization: str | None = Header(default=None)) -> None:
        if not state.verify_bearer(authorization):
            raise HTTPException(status_code=401, detail="invalid or missing bearer token")

    return require_bearer


def _register_status_routes(
    app: FastAPI,
    state: DaemonState,
    require_bearer: Callable[..., None],
) -> None:
    allowed_clients = frozenset(h.lower() for h in state.settings.allowed_client_hosts)

    @app.get("/api/v1/health")
    async def health() -> dict[str, Any]:
        audit_ok, count, _ = state.audit.verify_integrity()
        kill_state = state.kill_epoch.state()
        return {
            "status": "halted" if kill_state.killed else "ok",
            "kill_epoch": kill_state.kill_epoch,
            "killed": kill_state.killed,
            "audit_ok": audit_ok,
            "audit_entries": count,
            "stale_components": state.heartbeat_monitor.stale_components(),
        }

    @app.post("/api/v1/session")
    async def create_session(request: Request) -> dict[str, Any]:
        client_host = (request.client.host if request.client else "").lower()
        if client_host not in allowed_clients:
            raise HTTPException(status_code=403, detail="loopback client required")
        return {
            "session_token": state.session_token,
            "kill_epoch": state.kill_epoch.current_epoch,
            "issued_at_utc": datetime.now(UTC).isoformat(),
        }

    @app.get("/api/v1/audit", dependencies=[Depends(require_bearer)])
    async def get_audit(limit: int = 100, after_seq: int = 0) -> dict[str, Any]:
        ok, count_or_seq, reason = state.audit.verify_integrity()
        records = [r.model_dump(mode="json") for r in state.audit.list_records(limit, after_seq)]
        return {
            "integrity_ok": ok,
            "verified_count_or_error_seq": count_or_seq,
            "error_reason": reason,
            "records": records,
        }


def _register_control_routes(
    app: FastAPI,
    state: DaemonState,
    require_bearer: Callable[..., None],
) -> None:
    @app.post("/api/v1/heartbeat", dependencies=[Depends(require_bearer)])
    async def post_heartbeat(payload: HeartbeatPayload) -> dict[str, Any]:
        state.heartbeat_monitor.record(payload)
        kill_state = state.kill_epoch.state()
        return {
            "accepted": True,
            "component": payload.component,
            "kill_epoch": kill_state.kill_epoch,
            "killed": kill_state.killed,
        }

    @app.post("/api/v1/kill", dependencies=[Depends(require_bearer)])
    async def trigger_kill(body: KillRequest) -> dict[str, Any]:
        next_state = state.kill_epoch.bump(reason=body.reason, triggered_by=body.triggered_by)
        for hook in state.revocation_hooks:
            hook(next_state)
        record = state.audit.append(
            actor=body.triggered_by,
            action="kill_switch.trip",
            decision="revoked",
            kill_epoch=next_state.kill_epoch,
            taint_level=TaintLevel.TRUSTED_OWNER,
            side_effect_class=SideEffectClass.PRIVILEGED,
            details={"reason": next_state.reason},
        )
        await state.broadcast_event(
            {
                "type": "kill_switch",
                "kill_epoch": next_state.kill_epoch,
                "killed": next_state.killed,
                "reason": next_state.reason,
                "audit_seq": record.seq,
            }
        )
        return next_state.model_dump(mode="json")

    @app.post("/api/v1/resume", dependencies=[Depends(require_bearer)])
    async def resume_daemon(body: ResumeRequest) -> dict[str, Any]:
        next_state = state.kill_epoch.resume(reason=body.reason, triggered_by=body.triggered_by)
        record = state.audit.append(
            actor=body.triggered_by,
            action="kill_switch.resume",
            decision="resumed",
            kill_epoch=next_state.kill_epoch,
            taint_level=TaintLevel.TRUSTED_OWNER,
            side_effect_class=SideEffectClass.PRIVILEGED,
            details={"reason": next_state.reason},
        )
        await state.broadcast_event(
            {
                "type": "resume",
                "kill_epoch": next_state.kill_epoch,
                "killed": next_state.killed,
                "reason": next_state.reason,
                "audit_seq": record.seq,
            }
        )
        return next_state.model_dump(mode="json")


def _register_http_routes(app: FastAPI, state: DaemonState) -> None:
    require_bearer = _make_bearer_dependency(state)
    _register_status_routes(app, state, require_bearer)
    _register_control_routes(app, state, require_bearer)


def _register_ws_routes(app: FastAPI, state: DaemonState) -> None:
    allowed_hosts = frozenset(h.lower() for h in state.settings.allowed_hosts)

    @app.websocket("/ws/events")
    async def events_socket(websocket: WebSocket) -> None:
        host = _extract_host_without_port(websocket.headers.get("host", ""))
        origin = websocket.headers.get("origin")
        if host not in allowed_hosts or (
            origin is not None and not _is_allowed_origin(origin, allowed_hosts)
        ):
            await websocket.close(code=1008)
            return
        auth_header = websocket.headers.get("authorization")
        query_token = websocket.query_params.get("token")
        bearer_ok = state.verify_bearer(auth_header) or (
            query_token is not None and hmac.compare_digest(query_token, state.session_token)
        )
        if not bearer_ok:
            await websocket.close(code=1008)
            return
        await websocket.accept()
        state.ws_clients.add(websocket)
        kill_state = state.kill_epoch.state()
        await websocket.send_json(
            {"type": "hello", "kill_epoch": kill_state.kill_epoch, "killed": kill_state.killed}
        )
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            state.ws_clients.discard(websocket)


def create_app(
    settings: DaemonSettings,
    *,
    broker: SecretBroker | None = None,
    revocation_hook: Callable[[KillState], None] | None = None,
) -> FastAPI:
    """Create a configured localhost-only WinAI-OS FastAPI control plane."""
    state = _build_state(settings, broker=broker, revocation_hook=revocation_hook)
    allowed_hosts = frozenset(h.lower() for h in settings.allowed_hosts)

    @asynccontextmanager
    async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            state.close()

    app = FastAPI(title="WinAI-OS Daemon Control Plane", version="0.1.0", lifespan=_lifespan)
    app.state.daemon = state
    app.add_middleware(LocalOnlyMiddleware, allowed_hosts=allowed_hosts)
    _register_http_routes(app, state)
    _register_ws_routes(app, state)
    return app


def run_daemon(settings: DaemonSettings) -> None:
    """Run the daemon strictly bound to loopback via uvicorn."""
    import uvicorn

    app = create_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port)
