use crate::vault::VaultReader;
use reqwest::Client;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sprite_memory::ChatMessage;
use sprite_security::redact_secrets;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use zeroize::Zeroizing;

const CLOUDFLARE_DEFAULT_MODEL: &str = "@cf/meta/llama-3.3-70b-instruct-fp8-fast";
const CLOUD_FIRST_ORDER: &[&str] = &[
    "gemini",
    "groq",
    "openrouter",
    "nvidia_nim",
    "cloudflare",
    "openai",
    "ollama",
];
const LOCAL_FIRST_ORDER: &[&str] = &[
    "ollama",
    "gemini",
    "groq",
    "openrouter",
    "nvidia_nim",
    "cloudflare",
    "openai",
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ModelReply {
    pub provider: String,
    pub model: String,
    pub content: String,
    pub key_index: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ServiceStatus {
    pub ollama_host: String,
    pub ollama_model: String,
    pub gemini_keys: usize,
    pub groq_keys: usize,
    pub openrouter_keys: usize,
    pub nvidia_keys: usize,
    pub openai_keys: usize,
    pub tavily_keys: usize,
    pub brave_keys: usize,
    pub github_pat_keys: usize,
    pub twring_configured: bool,
    pub cloudflare_configured: bool,
    pub cooling_slots: usize,
}

/// Multi-key, multi-provider async router with HTTP 429 cooldown circuit breaker.
/// Keeps RTX 3050 6GB VRAM dedicated to Ollama (`main_gpu: 0`).
#[derive(Clone)]
pub struct ModelRouter {
    client: Client,
    vault: VaultReader,
    ollama_host: String,
    ollama_model: String,
    ollama_num_ctx: u32,
    ollama_keep_alive: String,
    cooldowns: Arc<Mutex<HashMap<String, Instant>>>,
}

impl ModelRouter {
    pub fn new(
        vault: VaultReader,
        ollama_host: impl Into<String>,
        ollama_model: impl Into<String>,
        ollama_num_ctx: u32,
        ollama_keep_alive: impl Into<String>,
    ) -> Self {
        let client = Client::builder()
            .timeout(Duration::from_secs(45))
            .build()
            .unwrap_or_else(|_| Client::new());
        Self {
            client,
            vault,
            ollama_host: ollama_host.into().trim_end_matches('/').to_string(),
            ollama_model: ollama_model.into(),
            ollama_num_ctx,
            ollama_keep_alive: ollama_keep_alive.into(),
            cooldowns: Arc::new(Mutex::new(HashMap::new())),
        }
    }

    fn slot_key(provider: &str, idx: usize) -> String {
        format!("{provider}#{idx}")
    }

    fn is_cooling(&self, provider: &str, idx: usize) -> bool {
        let now = Instant::now();
        self.cooldowns
            .lock()
            .ok()
            .and_then(|m| m.get(&Self::slot_key(provider, idx)).copied())
            .map(|until| now < until)
            .unwrap_or(false)
    }

    fn cool(&self, provider: &str, idx: usize, secs: u64) {
        if let Ok(mut map) = self.cooldowns.lock() {
            map.insert(Self::slot_key(provider, idx), Instant::now() + Duration::from_secs(secs));
        }
    }

    pub fn service_status(&self) -> ServiceStatus {
        let now = Instant::now();
        let cooling_slots = self
            .cooldowns
            .lock()
            .map(|m| m.values().filter(|&&u| now < u).count())
            .unwrap_or(0);
        ServiceStatus {
            ollama_host: self.ollama_host.clone(),
            ollama_model: self.ollama_model.clone(),
            gemini_keys: self.vault.key_pool("GEMINI_API_KEY", &["GOOGLE_API_KEY"]).len(),
            groq_keys: self.vault.key_pool("GROQ_API_KEY", &[]).len(),
            openrouter_keys: self.vault.key_pool("OPENROUTER_API_KEY", &[]).len(),
            nvidia_keys: self.vault.key_pool("NVIDIA_API_KEY", &[]).len(),
            openai_keys: self.vault.key_pool("OPENAI_API_KEY", &[]).len(),
            tavily_keys: self.vault.key_pool("TAVILY_API_KEY", &[]).len(),
            brave_keys: self.vault.key_pool("BRAVE_API_KEY", &["BRAVE_SEARCH_API_KEY"]).len(),
            github_pat_keys: self.vault.key_pool("GITHUB_PAT", &["GITHUB_TOKEN"]).len(),
            twring_configured: self.vault.get_secret("TWRING_TOKEN").is_some(),
            cloudflare_configured: self.resolve_provider_slots("cloudflare").is_some(),
            cooling_slots,
        }
    }

    pub async fn ollama_health(&self) -> Value {
        let url = format!("{}/api/tags", self.ollama_host);
        match self.client.get(&url).timeout(Duration::from_secs(3)).send().await {
            Ok(resp) if resp.status().is_success() => {
                let data: Value = resp.json().await.unwrap_or_else(|_| json!({}));
                let models: Vec<String> = data
                    .get("models")
                    .and_then(|v| v.as_array())
                    .map(|arr| {
                        arr.iter()
                            .filter_map(|m| m.get("name").and_then(|n| n.as_str()).map(str::to_string))
                            .collect()
                    })
                    .unwrap_or_default();
                json!({"ok": true, "host": self.ollama_host, "model": self.ollama_model, "models": models})
            }
            Ok(resp) => json!({"ok": false, "host": self.ollama_host, "status": resp.status().as_u16()}),
            Err(err) => json!({"ok": false, "host": self.ollama_host, "error": err.to_string()}),
        }
    }

    fn cloudflare_endpoint(&self) -> Option<String> {
        let account_id = self.vault.get_secret("CLOUDFLARE_ACCOUNT_ID")?;
        build_cloudflare_chat_url(account_id.as_str())
    }

    fn resolve_provider_slots(
        &self,
        provider: &str,
    ) -> Option<(String, &'static str, Vec<Zeroizing<String>>)> {
        let (base_url, model, env_name, aliases): (String, &'static str, &str, &[&str]) =
            match provider {
                "gemini" => (
                    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
                        .to_string(),
                    "gemini-3.5-flash-lite",
                    "GEMINI_API_KEY",
                    &["GOOGLE_API_KEY"],
                ),
                "groq" => (
                    "https://api.groq.com/openai/v1/chat/completions".to_string(),
                    "llama-3.3-70b-versatile",
                    "GROQ_API_KEY",
                    &[],
                ),
                "openrouter" => (
                    "https://openrouter.ai/api/v1/chat/completions".to_string(),
                    "meta-llama/llama-3.3-70b-instruct:free",
                    "OPENROUTER_API_KEY",
                    &[],
                ),
                "nvidia_nim" => (
                    "https://integrate.api.nvidia.com/v1/chat/completions".to_string(),
                    "nvidia/nemotron-3.5-lightning-30b-a3b",
                    "NVIDIA_API_KEY",
                    &[],
                ),
                "cloudflare" => (
                    self.cloudflare_endpoint()?,
                    CLOUDFLARE_DEFAULT_MODEL,
                    "CLOUDFLARE_API_TOKEN",
                    &[],
                ),
                "openai" => (
                    "https://api.openai.com/v1/chat/completions".to_string(),
                    "gpt-4o-mini",
                    "OPENAI_API_KEY",
                    &[],
                ),
                _ => return None,
            };
        let pool = self.vault.key_pool(env_name, aliases);
        if pool.is_empty() {
            return None;
        }
        Some((base_url, model, pool))
    }

    pub async fn chat(&self, messages: &[ChatMessage], prefer_cloud: bool) -> Result<ModelReply, String> {
        let order = provider_order(prefer_cloud);
        let mut last_err = String::from("no provider configured");

        for &provider in order {
            if provider == "ollama" {
                if self.is_cooling("ollama", 0) {
                    continue;
                }
                match self.call_ollama(messages).await {
                    Ok(reply) => return Ok(reply),
                    Err(e) => {
                        self.cool("ollama", 0, 20);
                        last_err = e;
                        continue;
                    }
                }
            }
            let Some((base_url, model, pool)) = self.resolve_provider_slots(provider) else {
                continue;
            };
            for (idx, key) in pool.iter().enumerate() {
                if self.is_cooling(provider, idx) {
                    continue;
                }
                match self
                    .call_openai_compat(provider, &base_url, key.as_str(), idx, model, messages)
                    .await
                {
                    Ok(reply) => return Ok(reply),
                    Err((code, msg)) => {
                        let wait = if code == 429 {
                            60
                        } else if code == 401 || code == 403 {
                            300
                        } else {
                            30
                        };
                        self.cool(provider, idx, wait);
                        last_err = format!("{provider}[{idx}]: {msg}");
                    }
                }
            }
        }
        Err(redact_secrets(&last_err))
    }

    async fn call_ollama(&self, messages: &[ChatMessage]) -> Result<ModelReply, String> {
        let url = format!("{}/api/chat", self.ollama_host);
        let attempts = [(self.ollama_num_ctx, Some(false)), (self.ollama_num_ctx.min(4096), None)];
        let mut last = String::new();
        for (nctx, think) in attempts {
            let mut body = json!({
                "model": self.ollama_model,
                "messages": messages,
                "stream": false,
                "keep_alive": self.ollama_keep_alive,
                "options": {"num_ctx": nctx, "main_gpu": 0}
            });
            if let Some(t) = think {
                body["think"] = json!(t);
            }
            let resp = self.client.post(&url).json(&body).send().await.map_err(|e| e.to_string())?;
            if resp.status().as_u16() == 400 {
                last = resp.text().await.unwrap_or_default();
                continue;
            }
            if !resp.status().is_success() {
                return Err(format!("HTTP {}", resp.status().as_u16()));
            }
            let data: Value = resp.json().await.map_err(|e| e.to_string())?;
            let content = data
                .get("message")
                .and_then(|m| m.get("content"))
                .and_then(|c| c.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            return Ok(ModelReply {
                provider: "ollama".to_string(),
                model: self.ollama_model.clone(),
                content: redact_secrets(&content),
                key_index: 0,
            });
        }
        Err(format!("Ollama 400: {}", &last[..last.len().min(200)]))
    }

    async fn call_openai_compat(
        &self,
        provider: &str,
        url: &str,
        api_key: &str,
        idx: usize,
        model: &str,
        messages: &[ChatMessage],
    ) -> Result<ModelReply, (u16, String)> {
        let body = json!({"model": model, "messages": messages, "temperature": 0.3});
        let resp = self
            .client
            .post(url)
            .bearer_auth(api_key)
            .json(&body)
            .send()
            .await
            .map_err(|e| (0_u16, redact_secrets(&e.without_url().to_string())))?;
        let code = resp.status().as_u16();
        if !resp.status().is_success() {
            return Err((code, format!("HTTP {code}")));
        }
        let data: Value = resp.json().await.map_err(|e| (code, e.to_string()))?;
        let content = extract_openai_compat_content(&data);
        Ok(ModelReply {
            provider: provider.to_string(),
            model: model.to_string(),
            content: redact_secrets(&content),
            key_index: idx,
        })
    }

    pub async fn web_search(&self, query: &str, max_results: usize) -> Value {
        let lim = max_results.clamp(1, 10);
        for (idx, key) in self.vault.key_pool("TAVILY_API_KEY", &[]).iter().enumerate() {
            if self.is_cooling("tavily", idx) {
                continue;
            }
            let res = self
                .client
                .post("https://api.tavily.com/search")
                .json(&json!({"api_key": key.as_str(), "query": query, "max_results": lim}))
                .send()
                .await;
            match res {
                Ok(r) if r.status().is_success() => {
                    let data: Value = r.json().await.unwrap_or_else(|_| json!({}));
                    return json!({"ok": true, "provider": "tavily", "results": data.get("results").cloned().unwrap_or_else(|| json!([]))});
                }
                _ => self.cool("tavily", idx, 60),
            }
        }
        for (idx, key) in self.vault.key_pool("BRAVE_API_KEY", &["BRAVE_SEARCH_API_KEY"]).iter().enumerate() {
            if self.is_cooling("brave", idx) {
                continue;
            }
            let res = self
                .client
                .get("https://api.search.brave.com/res/v1/web/search")
                .query(&[("q", query), ("count", &lim.to_string())])
                .header("X-Subscription-Token", key.as_str())
                .header("Accept", "application/json")
                .send()
                .await;
            match res {
                Ok(r) if r.status().is_success() => {
                    let data: Value = r.json().await.unwrap_or_else(|_| json!({}));
                    let hits = data.get("web").and_then(|w| w.get("results")).cloned().unwrap_or_else(|| json!([]));
                    return json!({"ok": true, "provider": "brave", "results": hits});
                }
                _ => self.cool("brave", idx, 60),
            }
        }
        json!({"ok": false, "error": "no_web_search_key_configured_or_rate_limited"})
    }
}

fn provider_order(prefer_cloud: bool) -> &'static [&'static str] {
    if prefer_cloud {
        CLOUD_FIRST_ORDER
    } else {
        LOCAL_FIRST_ORDER
    }
}

fn is_valid_cloudflare_account_id(account_id: &str) -> bool {
    let id = account_id.trim();
    (16..=64).contains(&id.len())
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

fn build_cloudflare_chat_url(account_id: &str) -> Option<String> {
    let id = account_id.trim();
    if !is_valid_cloudflare_account_id(id) {
        return None;
    }
    Some(format!(
        "https://api.cloudflare.com/client/v4/accounts/{id}/ai/v1/chat/completions"
    ))
}

fn extract_openai_compat_content(data: &Value) -> String {
    data.get("choices")
        .and_then(|c| c.get(0))
        .and_then(|c| c.get("message"))
        .and_then(|m| m.get("content"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use base64::Engine;
    use std::path::PathBuf;

    struct TempVaultDir {
        path: PathBuf,
    }

    impl TempVaultDir {
        fn new(label: &str) -> Self {
            let path = std::env::temp_dir()
                .join(format!("sprite_cf_router_{}_{}", std::process::id(), label));
            let _ = std::fs::remove_dir_all(&path);
            std::fs::create_dir_all(&path).expect("create temp vault dir");
            Self { path }
        }

        fn write_secret(&self, key_name: &str, value: &str) {
            let enc = base64::engine::general_purpose::STANDARD.encode(value);
            std::fs::write(
                self.path.join(format!("{key_name}.dpapi")),
                format!("DEV_ONLY:{enc}"),
            )
            .expect("write dev secret");
        }

        fn router(&self) -> ModelRouter {
            ModelRouter::new(
                VaultReader::new(&self.path),
                "http://127.0.0.1:11434",
                "qwen3:8b",
                4096,
                "5m",
            )
        }
    }

    impl Drop for TempVaultDir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.path);
        }
    }

    #[test]
    fn extract_openai_compat_content_handles_null_missing_and_valid() {
        let null_content = json!({"choices": [{"message": {"role": "assistant", "content": null}}]});
        assert_eq!(extract_openai_compat_content(&null_content), "");

        let missing_content = json!({"choices": [{"message": {"role": "assistant"}}]});
        assert_eq!(extract_openai_compat_content(&missing_content), "");

        let missing_choices = json!({});
        assert_eq!(extract_openai_compat_content(&missing_choices), "");

        let empty_choices = json!({"choices": []});
        assert_eq!(extract_openai_compat_content(&empty_choices), "");

        let non_string_content = json!({"choices": [{"message": {"content": 123}}]});
        assert_eq!(extract_openai_compat_content(&non_string_content), "");

        let valid_content = json!({"choices": [{"message": {"content": "  hello sprite  "}}]});
        assert_eq!(extract_openai_compat_content(&valid_content), "hello sprite");
    }

    #[test]
    fn cloudflare_account_id_validation_accepts_valid_and_rejects_invalid() {
        let hex32 = "0123456789abcdef0123456789abcdef";
        let min16 = "a1b2c3d4e5f6g7h8";
        let max64 = "a".repeat(64);
        assert!(is_valid_cloudflare_account_id(hex32));
        assert!(is_valid_cloudflare_account_id(min16));
        assert!(is_valid_cloudflare_account_id(&max64));
        assert!(is_valid_cloudflare_account_id("acct_id-with-1234"));
        assert!(is_valid_cloudflare_account_id(&format!("  {hex32}  ")));

        let short15 = "a".repeat(15);
        let long65 = "a".repeat(65);
        for invalid in [
            "",
            "   ",
            short15.as_str(),
            long65.as_str(),
            "../../../../etc/passwd",
            "0123456789abcdef/evil",
            "0123456789abcdef?foo=bar",
            "0123456789abcdef#frag",
            "01234567 89abcdef",
            "0123456789abcdeé",
        ] {
            assert!(
                !is_valid_cloudflare_account_id(invalid),
                "expected invalid account id: {invalid:?}"
            );
        }
    }

    #[test]
    fn build_cloudflare_chat_url_formats_valid_and_blocks_invalid() {
        let id = "0123456789abcdef0123456789abcdef";
        assert_eq!(
            build_cloudflare_chat_url(id).as_deref(),
            Some("https://api.cloudflare.com/client/v4/accounts/0123456789abcdef0123456789abcdef/ai/v1/chat/completions")
        );
        assert_eq!(
            build_cloudflare_chat_url(&format!("  {id}\n")).as_deref(),
            Some("https://api.cloudflare.com/client/v4/accounts/0123456789abcdef0123456789abcdef/ai/v1/chat/completions")
        );
        assert!(build_cloudflare_chat_url("too-short").is_none());
        assert!(build_cloudflare_chat_url("0123456789abcdef/../../admin").is_none());
    }

    #[test]
    fn cloudflare_missing_key_or_invalid_account_is_skipped() {
        let empty = TempVaultDir::new("empty");
        let router_empty = empty.router();
        assert!(router_empty.cloudflare_endpoint().is_none());
        assert!(router_empty.resolve_provider_slots("cloudflare").is_none());
        assert!(!router_empty.service_status().cloudflare_configured);

        let token_only = TempVaultDir::new("token_only");
        token_only.write_secret("CLOUDFLARE_API_TOKEN", "cf-test-token-placeholder");
        let router_token_only = token_only.router();
        assert!(router_token_only.cloudflare_endpoint().is_none());
        assert!(router_token_only.resolve_provider_slots("cloudflare").is_none());
        assert!(!router_token_only.service_status().cloudflare_configured);

        let id_only = TempVaultDir::new("id_only");
        id_only.write_secret("CLOUDFLARE_ACCOUNT_ID", "0123456789abcdef0123456789abcdef");
        let router_id_only = id_only.router();
        assert!(router_id_only.cloudflare_endpoint().is_some());
        assert!(router_id_only.resolve_provider_slots("cloudflare").is_none());
        assert!(!router_id_only.service_status().cloudflare_configured);

        let bad_id = TempVaultDir::new("bad_id");
        bad_id.write_secret("CLOUDFLARE_ACCOUNT_ID", "invalid/account/../id");
        bad_id.write_secret("CLOUDFLARE_API_TOKEN", "cf-test-token-placeholder");
        let router_bad_id = bad_id.router();
        assert!(router_bad_id.cloudflare_endpoint().is_none());
        assert!(router_bad_id.resolve_provider_slots("cloudflare").is_none());
        assert!(!router_bad_id.service_status().cloudflare_configured);

        let valid = TempVaultDir::new("valid");
        valid.write_secret("CLOUDFLARE_ACCOUNT_ID", "0123456789abcdef0123456789abcdef");
        valid.write_secret("CLOUDFLARE_API_TOKEN", "cf-test-token-placeholder");
        let router_valid = valid.router();
        let (url, model, pool) = router_valid
            .resolve_provider_slots("cloudflare")
            .expect("cloudflare slot should resolve");
        assert_eq!(
            url,
            "https://api.cloudflare.com/client/v4/accounts/0123456789abcdef0123456789abcdef/ai/v1/chat/completions"
        );
        assert_eq!(model, "@cf/meta/llama-3.3-70b-instruct-fp8-fast");
        assert_eq!(pool.len(), 1);
        assert!(router_valid.service_status().cloudflare_configured);
    }

    #[test]
    fn cloudflare_is_wired_into_failover_order_and_cooldown() {
        for prefer_cloud in [true, false] {
            let order = provider_order(prefer_cloud);
            let cf_pos = order
                .iter()
                .position(|&p| p == "cloudflare")
                .expect("cloudflare present in failover order");
            let openai_pos = order
                .iter()
                .position(|&p| p == "openai")
                .expect("openai present in failover order");
            assert!(cf_pos < openai_pos);
        }

        let dir = TempVaultDir::new("cooldown");
        let router = dir.router();
        assert!(!router.is_cooling("cloudflare", 0));
        router.cool("cloudflare", 0, 60);
        assert!(router.is_cooling("cloudflare", 0));
        assert_eq!(router.service_status().cooling_slots, 1);
    }

    #[test]
    fn service_status_serializes_cloudflare_configured_flag() {
        let dir = TempVaultDir::new("status_serde");
        let router = dir.router();
        let unconfigured_json =
            serde_json::to_value(router.service_status()).expect("serialize unconfigured status");
        assert_eq!(unconfigured_json["cloudflare_configured"], json!(false));

        let roundtrip_false: ServiceStatus =
            serde_json::from_value(unconfigured_json).expect("deserialize unconfigured status");
        assert!(!roundtrip_false.cloudflare_configured);

        dir.write_secret("CLOUDFLARE_ACCOUNT_ID", "0123456789abcdef0123456789abcdef");
        dir.write_secret("CLOUDFLARE_API_TOKEN", "cf-test-token-placeholder");
        let configured_json =
            serde_json::to_value(router.service_status()).expect("serialize configured status");
        assert_eq!(configured_json["cloudflare_configured"], json!(true));

        let roundtrip_true: ServiceStatus =
            serde_json::from_value(configured_json).expect("deserialize configured status");
        assert!(roundtrip_true.cloudflare_configured);
    }
}
