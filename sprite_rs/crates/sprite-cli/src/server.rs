//! Loopback-only Axum 0.7 HTTP + WebSocket API serving the Sprite HUD and local control routes.

use axum::{
    extract::{
        ws::{Message, WebSocket, WebSocketUpgrade},
        Query, State,
    },
    http::{header, HeaderValue, Method, StatusCode},
    response::IntoResponse,
    routing::{get, post},
    Json, Router,
};
use futures_util::{SinkExt, StreamExt};
use serde::Deserialize;
use serde_json::{json, Value};
use sprite_core::{read_telemetry, EventBus, OrbState, SpriteEvent, SpriteSettings};
use sprite_memory::{ChatMessage, ThreeTierMemory};
use sprite_models::ModelRouter;
use sprite_ring::SpriteRing;
use sprite_security::{redact_secrets, ApprovalToken, KillSwitch, RiskTier, ToolProposal};
use sprite_tools::{list_vendor_repos, open_app};
use std::collections::HashMap;
use std::net::SocketAddr;
use std::sync::{Arc, Mutex};
use tower_http::cors::{AllowOrigin, CorsLayer};
use tower_http::services::ServeDir;

pub struct AppState {
    pub cfg: SpriteSettings,
    pub events: EventBus,
    pub memory: ThreeTierMemory,
    pub router: ModelRouter,
    pub ring: SpriteRing,
    pub kill: Mutex<KillSwitch>,
    pub proposals: Mutex<HashMap<String, ToolProposal>>,
    pub session_token: String,
}

fn cors_layer() -> CorsLayer {
    CorsLayer::new()
        .allow_origin(AllowOrigin::predicate(|origin: &HeaderValue, _| {
            let Ok(s) = origin.to_str() else {
                return false;
            };
            s.starts_with("http://127.0.0.1")
                || s.starts_with("http://localhost")
                || s.starts_with("https://127.0.0.1")
                || s.starts_with("https://localhost")
        }))
        .allow_methods([Method::GET, Method::POST, Method::OPTIONS])
        .allow_headers([header::CONTENT_TYPE, header::AUTHORIZATION])
}

pub fn build_router(state: Arc<AppState>) -> Router {
    let hud_dir = state.cfg.hud_dist_dir.clone();
    let api = Router::new()
        .route("/api/v1/session", get(session))
        .route("/api/v1/health", get(health))
        .route("/api/v1/telemetry", get(telemetry))
        .route("/api/v1/repos", get(repos))
        .route("/api/v1/skills", get(skills))
        .route("/api/v1/keys", get(keys_status))
        .route("/api/v1/engines", get(engines_status))
        .route("/api/v1/self-dev/files", get(self_dev_files))
        .route("/api/v1/self-dev/history", get(self_dev_history))
        .route("/api/v1/memory", get(list_memory).post(save_memory))
        .route("/api/v1/audit", get(audit))
        .route("/api/v1/chat", post(chat))
        .route("/api/v1/open", post(open))
        .route("/api/v1/proposals", get(list_proposals).post(create_proposal))
        .route("/api/v1/approve", post(approve_proposal))
        .route("/api/v1/reject", post(reject_proposal))
        .route("/api/v1/kill", post(kill_switch))
        .route("/api/v1/resume", post(resume_switch))
        .route("/api/v1/twring/status", get(twring_status))
        .route("/api/v1/twring/ring", post(twring_ring))
        .route("/api/v1/twring/message", post(twring_message))
        .route("/api/v1/twring/words", post(twring_words))
        .route("/api/v1/twring/requests", get(twring_list_requests).post(twring_add_request))
        .route("/api/v1/twring/dnd", post(twring_dnd))
        .route("/ws/events", get(ws_events))
        .route("/ws/hud", get(ws_events))
        .layer(cors_layer())
        .with_state(state);

    if hud_dir.is_dir() {
        api.fallback_service(ServeDir::new(hud_dir))
    } else {
        api
    }
}

pub async fn run_server(state: Arc<AppState>, port: u16) -> anyhow::Result<()> {
    let app = build_router(state);
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    tracing::info!("sprite-rs listening on http://{addr}");
    let listener = tokio::net::TcpListener::bind(addr).await?;
    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await?;
    Ok(())
}

async fn shutdown_signal() {
    let _ = tokio::signal::ctrl_c().await;
}

async fn session(State(state): State<Arc<AppState>>) -> Json<Value> {
    Json(json!({"ok": true, "token": state.session_token}))
}

async fn health(State(state): State<Arc<AppState>>) -> Json<Value> {
    let ollama = state.router.ollama_health().await;
    let ollama_ok = ollama.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
    let models = ollama.get("models").cloned().unwrap_or_else(|| json!([]));
    let svc = state.router.service_status();
    let stopped = state.kill.lock().map(|k| k.stopped()).unwrap_or(false);
    Json(json!({
        "ok": true,
        "engine": "sprite-rs",
        "version": env!("CARGO_PKG_VERSION"),
        "bind_host": state.cfg.bind_host,
        "emergency_stopped": stopped,
        "killed": stopped,
        "ollama_ok": ollama_ok,
        "online": true,
        "active_model": state.cfg.ollama_model,
        "available_models": models,
        "routing_mode": state.cfg.routing_mode,
        "repo_mode": "all",
        "max_active_skills": state.cfg.max_active_skills,
        "num_ctx": state.cfg.ollama_num_ctx,
        "orb_state": "IDLE",
        "realtime_providers": {
            "gemini": svc.gemini_keys > 0,
            "openai": svc.openai_keys > 0,
        },
        "ollama": ollama,
        "services": svc,
        "repos_count": list_vendor_repos(&state.cfg.vendor_dir).len(),
        "skills_count": state.memory.list_skills().len(),
    }))
}

async fn keys_status(State(state): State<Arc<AppState>>) -> Json<Value> {
    let svc = state.router.service_status();
    let rows = vec![
        json!({"name": "GEMINI_API_KEY", "configured": svc.gemini_keys > 0, "count": svc.gemini_keys}),
        json!({"name": "GROQ_API_KEY", "configured": svc.groq_keys > 0, "count": svc.groq_keys}),
        json!({"name": "OPENROUTER_API_KEY", "configured": svc.openrouter_keys > 0, "count": svc.openrouter_keys}),
        json!({"name": "NVIDIA_API_KEY", "configured": svc.nvidia_keys > 0, "count": svc.nvidia_keys}),
        json!({"name": "OPENAI_API_KEY", "configured": svc.openai_keys > 0, "count": svc.openai_keys}),
        json!({"name": "TAVILY_API_KEY", "configured": svc.tavily_keys > 0, "count": svc.tavily_keys}),
        json!({"name": "BRAVE_API_KEY", "configured": svc.brave_keys > 0, "count": svc.brave_keys}),
        json!({"name": "GITHUB_PAT", "configured": svc.github_pat_keys > 0, "count": svc.github_pat_keys}),
        json!({"name": "TWRING_TOKEN", "configured": svc.twring_configured, "count": usize::from(svc.twring_configured)}),
    ];
    Json(json!({"ok": true, "keys": rows}))
}

async fn engines_status(State(state): State<Arc<AppState>>) -> Json<Value> {
    let repos = list_vendor_repos(&state.cfg.vendor_dir);
    let total = repos.len();
    let isolated = repos.iter().filter(|r| r.license_isolated).count();
    let engines: Vec<Value> = repos
        .into_iter()
        .map(|r| json!({"name": r.name, "status": if r.license_isolated { "license_isolated" } else { "indexed" }, "enabled": !r.license_isolated}))
        .collect();
    Json(json!({
        "ok": true,
        "engines": engines,
        "summary": {"total": total, "enabled": total - isolated, "license_isolated": isolated, "runtime": "sprite-rs"}
    }))
}

async fn self_dev_files() -> Json<Value> {
    Json(json!({"ok": true, "files": [], "note": "Self-dev editing runs via the Python sidecar"}))
}

async fn self_dev_history() -> Json<Value> {
    Json(json!({"ok": true, "history": []}))
}

#[derive(Deserialize)]
struct CreateProposalReq {
    tool_name: String,
    #[serde(default)]
    args: Value,
    #[serde(default)]
    summary: String,
    #[serde(default = "default_source_trust")]
    source_trust: String,
    #[serde(default = "default_tier")]
    risk_tier: u8,
}

fn default_source_trust() -> String {
    "user".to_string()
}

fn default_tier() -> u8 {
    2
}

async fn list_proposals(State(state): State<Arc<AppState>>) -> Json<Value> {
    let list: Vec<ToolProposal> = state
        .proposals
        .lock()
        .map(|m| m.values().cloned().collect())
        .unwrap_or_default();
    Json(json!({"ok": true, "count": list.len(), "proposals": list}))
}

async fn create_proposal(
    State(state): State<Arc<AppState>>,
    Json(body): Json<CreateProposalReq>,
) -> Json<Value> {
    let tier = match body.risk_tier {
        0 => RiskTier::ReadOnly,
        1 => RiskTier::ScopedWrite,
        3 => RiskTier::StrictLock,
        _ => RiskTier::Mutation,
    };
    let prop = ToolProposal::new(
        "sprite-rs",
        body.tool_name,
        body.args,
        tier,
        body.summary,
        body.source_trust,
    );
    let pid = prop.proposal_id.clone();
    let sha = prop.args_sha256();
    if let Ok(mut m) = state.proposals.lock() {
        m.insert(pid.clone(), prop.clone());
    }
    state.memory.log_audit("proposal_created", prop.effective_tier() as u8, "pending", &pid);
    Json(json!({"ok": true, "proposal": prop, "args_sha256": sha}))
}

#[derive(Deserialize)]
struct DecisionReq {
    proposal_id: String,
    #[serde(default)]
    args_sha256: Option<String>,
}

async fn approve_proposal(
    State(state): State<Arc<AppState>>,
    Json(body): Json<DecisionReq>,
) -> impl IntoResponse {
    let Some(prop) = state.proposals.lock().ok().and_then(|mut m| m.remove(&body.proposal_id)) else {
        return (StatusCode::NOT_FOUND, Json(json!({"ok": false, "error": "proposal_not_found"})));
    };
    if let Some(expected) = body.args_sha256 {
        if expected != prop.args_sha256() {
            return (StatusCode::CONFLICT, Json(json!({"ok": false, "error": "args_sha256_mismatch"})));
        }
    }
    let token = ApprovalToken::issue(&prop, "hud", 60);
    if let Err(e) = token.verify(&prop) {
        return (StatusCode::CONFLICT, Json(json!({"ok": false, "error": e})));
    }
    state.ring.cancel_approval_ring(&prop.proposal_id);
    state.memory.log_audit(&prop.tool_name, prop.effective_tier() as u8, "approved", &prop.proposal_id);
    (StatusCode::OK, Json(json!({"ok": true, "proposal_id": prop.proposal_id, "args_sha256": token.args_sha256})))
}

async fn reject_proposal(
    State(state): State<Arc<AppState>>,
    Json(body): Json<DecisionReq>,
) -> Json<Value> {
    let removed = state
        .proposals
        .lock()
        .ok()
        .and_then(|mut m| m.remove(&body.proposal_id))
        .is_some();
    state.ring.cancel_approval_ring(&body.proposal_id);
    if removed {
        state.memory.log_audit("proposal_rejected", 1, "rejected", &body.proposal_id);
    }
    Json(json!({"ok": removed, "proposal_id": body.proposal_id}))
}

async fn telemetry() -> Json<Value> {
    Json(serde_json::to_value(read_telemetry()).unwrap_or_else(|_| json!({"ok": false})))
}

async fn repos(State(state): State<Arc<AppState>>) -> Json<Value> {
    let list = list_vendor_repos(&state.cfg.vendor_dir);
    Json(json!({"ok": true, "count": list.len(), "repos": list}))
}

async fn skills(State(state): State<Arc<AppState>>) -> Json<Value> {
    let list = state.memory.list_skills();
    Json(json!({"ok": true, "count": list.len(), "skills": list}))
}

async fn list_memory(
    State(state): State<Arc<AppState>>,
    Query(params): Query<HashMap<String, String>>,
) -> Json<Value> {
    let q = params.get("q").map(String::as_str).unwrap_or("");
    let facts = state.memory.search_facts(q, 50);
    Json(json!({"ok": true, "count": facts.len(), "facts": facts}))
}

#[derive(Deserialize)]
struct SaveMemoryReq {
    category: Option<String>,
    key: String,
    value: String,
}

async fn save_memory(
    State(state): State<Arc<AppState>>,
    Json(body): Json<SaveMemoryReq>,
) -> impl IntoResponse {
    let cat = body.category.unwrap_or_else(|| "general".to_string());
    match state.memory.remember_fact(&cat, &body.key, &body.value, "hud") {
        Ok(()) => {
            state.memory.log_audit("save_memory", 1, "ok", &body.key);
            (StatusCode::OK, Json(json!({"ok": true, "key": body.key})))
        }
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": redact_secrets(&e)})),
        ),
    }
}

async fn audit(State(state): State<Arc<AppState>>) -> Json<Value> {
    let entries = state.memory.recent_audit(50);
    Json(json!({"ok": true, "count": entries.len(), "entries": entries}))
}

#[derive(Deserialize)]
struct ChatReq {
    prompt: Option<String>,
    message: Option<String>,
    prefer_cloud: Option<bool>,
}

async fn chat(State(state): State<Arc<AppState>>, Json(body): Json<ChatReq>) -> impl IntoResponse {
    if state.kill.lock().map(|k| k.stopped()).unwrap_or(false) {
        return (
            StatusCode::LOCKED,
            Json(json!({"ok": false, "error": "emergency_stop_active"})),
        );
    }
    let prompt = body.prompt.or(body.message).unwrap_or_default().trim().to_string();
    if prompt.is_empty() {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "empty_prompt"})),
        );
    }
    state
        .events
        .publish(SpriteEvent::new("chat_start", OrbState::Thinking, &prompt, json!({})));
    state.memory.push_l1("user", prompt.clone());
    let mut messages = vec![ChatMessage {
        role: "system".to_string(),
        content: "You are S.P.R.I.T.E., a concise, accurate, local-first Spider-Protocol personal assistant running on native Rust.".to_string(),
    }];
    messages.extend(state.memory.recent_l1());
    match state
        .router
        .chat(&messages, body.prefer_cloud.unwrap_or(false))
        .await
    {
        Ok(reply) => {
            state.memory.push_l1("assistant", reply.content.clone());
            state.memory.log_audit(
                "chat",
                0,
                "ok",
                &format!("{}:{}", reply.provider, reply.model),
            );
            state.events.publish(SpriteEvent::new(
                "chat_reply",
                OrbState::Speaking,
                &reply.content,
                json!({"provider": reply.provider, "model": reply.model}),
            ));
            (
                StatusCode::OK,
                Json(json!({"ok": true, "reply": reply.content, "provider": reply.provider, "model": reply.model})),
            )
        }
        Err(e) => {
            state.events.publish(SpriteEvent::new(
                "chat_error",
                OrbState::Idle,
                &e,
                json!({}),
            ));
            (
                StatusCode::BAD_GATEWAY,
                Json(json!({"ok": false, "error": redact_secrets(&e)})),
            )
        }
    }
}

#[derive(Deserialize)]
struct OpenReq {
    app: String,
}

async fn open(State(state): State<Arc<AppState>>, Json(body): Json<OpenReq>) -> impl IntoResponse {
    if state.kill.lock().map(|k| k.stopped()).unwrap_or(false) {
        return (
            StatusCode::LOCKED,
            Json(json!({"ok": false, "error": "emergency_stop_active"})),
        );
    }
    let res = open_app(&body.app);
    let status = if res.get("ok").and_then(|v| v.as_bool()).unwrap_or(false) {
        "ok"
    } else {
        "error"
    };
    state.memory.log_audit("open_app", 1, status, &body.app);
    (StatusCode::OK, Json(res))
}

async fn kill_switch(State(state): State<Arc<AppState>>) -> Json<Value> {
    if let Ok(mut k) = state.kill.lock() {
        k.trigger("Emergency stop engaged from HUD");
    }
    state.memory.log_audit("kill_switch", 3, "stopped", "HUD emergency stop");
    state.events.publish(SpriteEvent::new(
        "kill_switch",
        OrbState::Idle,
        "Emergency stop engaged",
        json!({}),
    ));
    Json(json!({"ok": true, "emergency_stopped": true}))
}

async fn resume_switch(State(state): State<Arc<AppState>>) -> Json<Value> {
    if let Ok(mut k) = state.kill.lock() {
        k.reset();
    }
    state.memory.log_audit("session_resumed", 1, "ok", "Resumed from HUD");
    state.events.publish(SpriteEvent::new(
        "session_resumed",
        OrbState::Idle,
        "Session resumed",
        json!({}),
    ));
    Json(json!({"ok": true, "emergency_stopped": false}))
}

async fn twring_status(State(state): State<Arc<AppState>>) -> Json<Value> {
    Json(state.ring.status())
}

#[derive(Deserialize)]
struct ReasonReq {
    reason: String,
}

async fn twring_ring(State(state): State<Arc<AppState>>, Json(body): Json<ReasonReq>) -> Json<Value> {
    Json(state.ring.ring_owner(&body.reason).await)
}

#[derive(Deserialize)]
struct TextReq {
    text: String,
}

async fn twring_message(State(state): State<Arc<AppState>>, Json(body): Json<TextReq>) -> Json<Value> {
    Json(state.ring.message_owner(&body.text))
}

#[derive(Deserialize)]
struct WordsReq {
    words: Vec<String>,
}

async fn twring_words(State(state): State<Arc<AppState>>, Json(body): Json<WordsReq>) -> Json<Value> {
    Json(state.ring.add_words(&body.words))
}

async fn twring_list_requests(State(state): State<Arc<AppState>>) -> Json<Value> {
    Json(state.ring.list_requests())
}

async fn twring_add_request(State(state): State<Arc<AppState>>, Json(body): Json<TextReq>) -> Json<Value> {
    Json(state.ring.log_request(&body.text))
}

#[derive(Deserialize)]
struct DndReq {
    enabled: bool,
}

async fn twring_dnd(State(state): State<Arc<AppState>>, Json(body): Json<DndReq>) -> Json<Value> {
    Json(state.ring.set_dnd(body.enabled))
}

async fn ws_events(ws: WebSocketUpgrade, State(state): State<Arc<AppState>>) -> impl IntoResponse {
    ws.on_upgrade(move |socket| handle_ws(socket, state.events.clone()))
}

async fn handle_ws(socket: WebSocket, bus: EventBus) {
    let (mut sender, mut receiver) = socket.split();
    let mut rx = bus.subscribe();
    let send_task = tokio::spawn(async move {
        while let Ok(evt) = rx.recv().await {
            if let Ok(payload) = serde_json::to_string(&evt) {
                if sender.send(Message::Text(payload)).await.is_err() {
                    break;
                }
            }
        }
    });
    while let Some(Ok(msg)) = receiver.next().await {
        if matches!(msg, Message::Close(_)) {
            break;
        }
    }
    send_task.abort();
}
