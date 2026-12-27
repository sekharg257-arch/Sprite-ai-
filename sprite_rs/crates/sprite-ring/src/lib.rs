//! `sprite-ring` — clean-room Apache-2.0 Rust port of SpriteRing (inspired by `saasagelabs/twring`).

use chrono::Utc;
use once_cell::sync::Lazy;
use regex::Regex;
use reqwest::Client;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sprite_core::{EventBus, OrbState, SpriteEvent};
use sprite_security::{redact_secrets, validate_external_url};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tokio::task::JoinHandle;
use uuid::Uuid;

pub const DEFAULT_TWRING_MCP_URL: &str = "https://api.twring.com/mcp";
pub const MAX_RING_CHARS: usize = 140;
pub const MAX_RINGS_PER_HOUR: usize = 6;
pub const MAX_WORDS: usize = 40;
pub const MAX_WORD_LEN: usize = 50;

static TAG_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"<[^>]+>|⟪[^⟫]*⟫").expect("valid"));
static URL_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"https?://\S+").expect("valid"));
static MD_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"[`*_#>~]+").expect("valid"));

pub fn sanitize_ring_text(raw: &str) -> String {
    let redacted = redact_secrets(raw);
    let no_tags = TAG_RE.replace_all(&redacted, " ");
    let no_urls = URL_RE.replace_all(&no_tags, "");
    let no_md = MD_RE.replace_all(&no_urls, " ");
    let clean = no_md.split_whitespace().collect::<Vec<_>>().join(" ");
    if clean.chars().count() <= MAX_RING_CHARS {
        return clean;
    }
    let clipped: String = clean.chars().take(MAX_RING_CHARS - 1).collect();
    let trimmed = clipped
        .rsplit_once(' ')
        .map(|(head, _)| head)
        .unwrap_or(&clipped)
        .trim();
    format!("{trimmed}…")
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct RingState {
    pub dnd: bool,
    pub rings: Vec<Value>,
    pub messages: Vec<Value>,
    pub replies: Vec<Value>,
    pub words: Vec<String>,
    pub requests: Vec<Value>,
}

#[derive(Clone)]
pub struct SpriteRing {
    state_path: PathBuf,
    requests_md: PathBuf,
    mcp_url: String,
    token: Option<String>,
    events: EventBus,
    client: Client,
    timers: Arc<Mutex<HashMap<String, JoinHandle<()>>>>,
}

impl SpriteRing {
    pub fn new(data_dir: &Path, token: Option<String>, events: EventBus) -> Self {
        let _ = std::fs::create_dir_all(data_dir);
        let client = Client::builder()
            .timeout(Duration::from_secs(12))
            .build()
            .unwrap_or_else(|_| Client::new());
        Self {
            state_path: data_dir.join("twring_state.json"),
            requests_md: data_dir.join("twring_requests.md"),
            mcp_url: DEFAULT_TWRING_MCP_URL.to_string(),
            token: token.filter(|s| !s.trim().is_empty()),
            events,
            client,
            timers: Arc::new(Mutex::new(HashMap::new())),
        }
    }

    fn load(&self) -> RingState {
        std::fs::read_to_string(&self.state_path)
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }

    fn save(&self, mut state: RingState) {
        if state.rings.len() > 60 {
            let drain = state.rings.len() - 60;
            state.rings.drain(0..drain);
        }
        if state.messages.len() > 100 {
            let drain = state.messages.len() - 100;
            state.messages.drain(0..drain);
        }
        if let Ok(json) = serde_json::to_string_pretty(&state) {
            let _ = std::fs::write(&self.state_path, json);
        }
        let mut lines = vec!["# S.P.R.I.T.E. Call Requests (twring-requests.md)".to_string(), String::new()];
        for item in &state.requests {
            let done = item.get("done").and_then(|v| v.as_bool()).unwrap_or(false);
            let mark = if done { "x" } else { " " };
            let id = item.get("id").and_then(|v| v.as_str()).unwrap_or("?");
            let text = item.get("text").and_then(|v| v.as_str()).unwrap_or("");
            lines.push(format!("- [{mark}] `{id}`: {text}"));
        }
        let _ = std::fs::write(&self.requests_md, lines.join("\n") + "\n");
    }

    fn now_epoch() -> f64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0)
    }

    fn rings_last_hour(state: &RingState) -> usize {
        let cutoff = Self::now_epoch() - 3600.0;
        state
            .rings
            .iter()
            .filter(|r| r.get("epoch").and_then(|v| v.as_f64()).unwrap_or(0.0) >= cutoff)
            .count()
    }

    pub fn status(&self) -> Value {
        let state = self.load();
        let recent = Self::rings_last_hour(&state);
        let unread = state
            .replies
            .iter()
            .filter(|r| !r.get("read").and_then(|v| v.as_bool()).unwrap_or(false))
            .count();
        let open_reqs = state
            .requests
            .iter()
            .filter(|r| !r.get("done").and_then(|v| v.as_bool()).unwrap_or(false))
            .count();
        json!({
            "ok": true,
            "mode": if self.token.is_some() { "remote_plus_local" } else { "local_only" },
            "remote_url": self.mcp_url,
            "remote_token_configured": self.token.is_some(),
            "dnd": state.dnd,
            "can_ring_now": !state.dnd && recent < MAX_RINGS_PER_HOUR,
            "rings_last_hour": recent,
            "max_rings_per_hour": MAX_RINGS_PER_HOUR,
            "unread_replies": unread,
            "words_count": state.words.len(),
            "max_words": MAX_WORDS,
            "words": state.words,
            "open_call_requests": open_reqs,
        })
    }

    pub fn set_dnd(&self, enabled: bool) -> Value {
        let mut state = self.load();
        state.dnd = enabled;
        self.save(state);
        json!({"ok": true, "dnd": enabled})
    }

    pub fn message_owner(&self, text: &str) -> Value {
        let clean = redact_secrets(text.trim());
        if clean.is_empty() {
            return json!({"ok": false, "error": "empty_message"});
        }
        let entry = json!({
            "id": format!("msg-{}", &Uuid::new_v4().simple().to_string()[..8]),
            "text": clean,
            "created_at": Utc::now().to_rfc3339(),
        });
        let mut state = self.load();
        state.messages.push(entry.clone());
        self.save(state);
        self.events.publish(SpriteEvent::new("twring_message", OrbState::Speaking, "message saved", entry.clone()));
        json!({"ok": true, "message": entry})
    }

    pub async fn ring_owner(&self, reason: &str) -> Value {
        let clean = sanitize_ring_text(reason);
        if clean.is_empty() {
            return json!({"ok": false, "error": "empty_ring_reason"});
        }
        let mut state = self.load();
        let recent = Self::rings_last_hour(&state);
        if state.dnd {
            drop(state);
            self.message_owner(&format!("[Ring held - DND ON] {clean}"));
            return json!({"ok": false, "delivered": "chat", "ring": "refused", "why": "dnd_enabled", "reason": clean});
        }
        if recent >= MAX_RINGS_PER_HOUR {
            drop(state);
            self.message_owner(&format!("[Ring held - 6/hr cap] {clean}"));
            return json!({"ok": false, "delivered": "chat", "ring": "refused", "why": "rate_limit_6_per_hour", "reason": clean});
        }

        let mut remote_ok = false;
        if let Some(tok) = &self.token {
            if validate_external_url(&self.mcp_url, false).is_ok() {
                let rpc = json!({
                    "jsonrpc": "2.0",
                    "id": Uuid::new_v4().simple().to_string(),
                    "method": "tools/call",
                    "params": {"name": "ring_me", "arguments": {"reason": clean}}
                });
                if let Ok(resp) = self.client.post(&self.mcp_url).bearer_auth(tok).json(&rpc).send().await {
                    remote_ok = resp.status().is_success();
                }
            }
        }

        let rec = json!({
            "id": format!("ring-{}", &Uuid::new_v4().simple().to_string()[..8]),
            "reason": clean,
            "epoch": Self::now_epoch(),
            "created_at": Utc::now().to_rfc3339(),
            "channel": if remote_ok { "remote_and_local" } else { "local_hud" },
        });
        state.rings.push(rec.clone());
        self.save(state);
        self.events.publish(SpriteEvent::new("twring_ring", OrbState::Speaking, &clean, rec.clone()));
        json!({"ok": true, "delivered": "ring", "ring": rec, "rings_last_hour": recent + 1})
    }

    pub fn add_words(&self, words: &[String]) -> Value {
        let mut state = self.load();
        let mut added = Vec::new();
        let mut not_added = Vec::new();
        for w in words {
            let trimmed: String = redact_secrets(w).split_whitespace().collect::<Vec<_>>().join(" ");
            if trimmed.is_empty() {
                continue;
            }
            let capped: String = trimmed.chars().take(MAX_WORD_LEN).collect();
            if state.words.iter().any(|x| x.eq_ignore_ascii_case(&capped)) {
                continue;
            }
            if state.words.len() >= MAX_WORDS {
                not_added.push(capped);
            } else {
                state.words.push(capped.clone());
                added.push(capped);
            }
        }
        let count = state.words.len();
        self.save(state);
        json!({"ok": true, "added": added, "not_added": not_added, "words_count": count})
    }

    pub fn log_request(&self, text: &str) -> Value {
        let clean = redact_secrets(text.trim());
        if clean.is_empty() {
            return json!({"ok": false, "error": "empty_request"});
        }
        let entry = json!({
            "id": format!("req-{}", &Uuid::new_v4().simple().to_string()[..6]),
            "text": clean,
            "done": false,
            "created_at": Utc::now().to_rfc3339(),
        });
        let mut state = self.load();
        state.requests.push(entry.clone());
        self.save(state);
        json!({"ok": true, "request": entry})
    }

    pub fn list_requests(&self) -> Value {
        let state = self.load();
        let open: Vec<Value> = state
            .requests
            .into_iter()
            .filter(|r| !r.get("done").and_then(|v| v.as_bool()).unwrap_or(false))
            .collect();
        json!({"ok": true, "count": open.len(), "requests": open})
    }

    pub fn schedule_approval_ring(&self, proposal_id: String, reason: String, delay: Duration) {
        self.cancel_approval_ring(&proposal_id);
        let me = self.clone();
        let pid = proposal_id.clone();
        let handle = tokio::spawn(async move {
            tokio::time::sleep(delay).await;
            let _ = me.ring_owner(&format!("Waiting on your approval: {reason}")).await;
            if let Ok(mut map) = me.timers.lock() {
                map.remove(&pid);
            }
        });
        if let Ok(mut map) = self.timers.lock() {
            map.insert(proposal_id, handle);
        }
    }

    pub fn cancel_approval_ring(&self, proposal_id: &str) -> bool {
        if let Ok(mut map) = self.timers.lock() {
            if let Some(handle) = map.remove(proposal_id) {
                handle.abort();
                return true;
            }
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitizes_and_caps_ring_text() {
        let raw = "**Done** <tag> https://example.com ".to_string() + &"word ".repeat(40);
        let out = sanitize_ring_text(&raw);
        assert!(out.chars().count() <= MAX_RING_CHARS);
        assert!(!out.contains("**"));
        assert!(!out.contains("https://"));
    }

    #[tokio::test]
    async fn enforces_rate_limit_and_dnd() {
        let dir = std::env::temp_dir().join(format!("sprite_ring_{}", Uuid::new_v4().simple()));
        let ring = SpriteRing::new(&dir, None, EventBus::new(16));
        for i in 0..MAX_RINGS_PER_HOUR {
            assert_eq!(ring.ring_owner(&format!("msg {i}")).await["ok"], true);
        }
        let seventh = ring.ring_owner("too many").await;
        assert_eq!(seventh["why"], "rate_limit_6_per_hour");
        ring.set_dnd(true);
        assert_eq!(ring.ring_owner("muted").await["why"], "dnd_enabled");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
