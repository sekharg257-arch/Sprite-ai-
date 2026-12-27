use crate::vault::VaultReader;
use reqwest::Client;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sprite_memory::ChatMessage;
use sprite_security::redact_secrets;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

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

    pub async fn chat(&self, messages: &[ChatMessage], prefer_cloud: bool) -> Result<ModelReply, String> {
        let order: &[&str] = if prefer_cloud {
            &["gemini", "groq", "openrouter", "nvidia_nim", "openai", "ollama"]
        } else {
            &["ollama", "gemini", "groq", "openrouter", "nvidia_nim", "openai"]
        };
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
            let (base_url, model, env_name, aliases): (&str, &str, &str, &[&str]) = match provider {
                "gemini" => (
                    "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                    "gemini-3.5-flash-lite",
                    "GEMINI_API_KEY",
                    &["GOOGLE_API_KEY"],
                ),
                "groq" => (
                    "https://api.groq.com/openai/v1/chat/completions",
                    "llama-3.3-70b-versatile",
                    "GROQ_API_KEY",
                    &[],
                ),
                "openrouter" => (
                    "https://openrouter.ai/api/v1/chat/completions",
                    "meta-llama/llama-3.3-70b-instruct:free",
                    "OPENROUTER_API_KEY",
                    &[],
                ),
                "nvidia_nim" => (
                    "https://integrate.api.nvidia.com/v1/chat/completions",
                    "nvidia/nemotron-3.5-lightning-30b-a3b",
                    "NVIDIA_API_KEY",
                    &[],
                ),
                _ => (
                    "https://api.openai.com/v1/chat/completions",
                    "gpt-4o-mini",
                    "OPENAI_API_KEY",
                    &[],
                ),
            };
            let pool = self.vault.key_pool(env_name, aliases);
            for (idx, key) in pool.iter().enumerate() {
                if self.is_cooling(provider, idx) {
                    continue;
                }
                match self.call_openai_compat(provider, base_url, key.as_str(), idx, model, messages).await {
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
            .map_err(|e| (0_u16, redact_secrets(&e.to_string())))?;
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
}
