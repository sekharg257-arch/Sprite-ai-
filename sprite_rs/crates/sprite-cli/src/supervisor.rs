//! Lightweight native Rust supervisor (`~11 MB` RAM, `0 MB` VRAM).
//! Monitors Ollama GPU-0 (`:11434`), Python core (`:8000`), and `data/reload_requested.json`
//! emitted after a verified self-heal patch, restarting cleanly with bounded exponential backoff.

use reqwest::Client;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReloadRequest {
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub path: String,
}

#[derive(Debug, Clone)]
pub struct BackoffTracker {
    attempts: u32,
    last_restart: Option<Instant>,
    base_secs: u64,
    max_secs: u64,
}

impl BackoffTracker {
    pub fn new(base_secs: u64, max_secs: u64) -> Self {
        Self {
            attempts: 0,
            last_restart: None,
            base_secs: base_secs.max(1),
            max_secs: max_secs.max(base_secs.max(1)),
        }
    }

    pub fn delay_secs(&self) -> u64 {
        let shift = self.attempts.min(6);
        self.base_secs.saturating_mul(1_u64 << shift).min(self.max_secs)
    }

    pub fn can_restart_now(&self, now: Instant) -> bool {
        match self.last_restart {
            None => true,
            Some(prev) => now.duration_since(prev) >= Duration::from_secs(self.delay_secs()),
        }
    }

    pub fn record_restart(&mut self, now: Instant) {
        self.last_restart = Some(now);
        self.attempts = self.attempts.saturating_add(1);
    }

    pub fn record_healthy(&mut self) {
        self.attempts = 0;
    }
}

pub fn consume_reload_flag(flag_path: &Path) -> Option<ReloadRequest> {
    if !flag_path.is_file() {
        return None;
    }
    let raw = std::fs::read_to_string(flag_path).ok()?;
    let _ = std::fs::remove_file(flag_path);
    serde_json::from_str::<ReloadRequest>(&raw).ok().or_else(|| {
        Some(ReloadRequest {
            reason: "reload".to_string(),
            path: String::new(),
        })
    })
}

fn find_ollama_exe() -> Option<PathBuf> {
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        let cand = PathBuf::from(local).join("Programs").join("Ollama").join("ollama.exe");
        if cand.is_file() {
            return Some(cand);
        }
    }
    Some(PathBuf::from("ollama"))
}

fn spawn_ollama_gpu0() -> Option<Child> {
    let exe = find_ollama_exe()?;
    Command::new(exe)
        .arg("serve")
        .env("CUDA_VISIBLE_DEVICES", "0")
        .env("OLLAMA_MAX_LOADED_MODELS", "1")
        .env("OLLAMA_NUM_PARALLEL", "1")
        .env("OLLAMA_KEEP_ALIVE", "2m")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .ok()
}

fn spawn_python_core(workspace_root: &Path, port: u16) -> Option<Child> {
    let sprite_exe = workspace_root.join(".venv").join("Scripts").join("sprite.exe");
    let exe = if sprite_exe.is_file() {
        sprite_exe
    } else {
        PathBuf::from("sprite")
    };
    Command::new(exe)
        .args(["serve", "--port", &port.to_string()])
        .current_dir(workspace_root)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .ok()
}

async fn endpoint_ok(client: &Client, url: &str) -> bool {
    matches!(client.get(url).send().await, Ok(r) if r.status().is_success())
}

pub async fn run_supervisor_once(
    workspace_root: PathBuf,
    data_dir: PathBuf,
    port: u16,
) -> anyhow::Result<serde_json::Value> {
    let client = Client::builder().timeout(Duration::from_secs(3)).build()?;
    let ollama_url = "http://127.0.0.1:11434/api/tags";
    let core_url = format!("http://127.0.0.1:{port}/api/v1/health");
    let flag_path = data_dir.join("reload_requested.json");

    let ollama_ok = endpoint_ok(&client, ollama_url).await;
    let core_ok = endpoint_ok(&client, &core_url).await;
    let reload_pending = flag_path.is_file();

    Ok(serde_json::json!({
        "ok": true,
        "workspace_root": workspace_root,
        "port": port,
        "ollama_ok": ollama_ok,
        "core_ok": core_ok,
        "reload_pending": reload_pending,
    }))
}

pub async fn run_supervisor(workspace_root: PathBuf, data_dir: PathBuf, port: u16, interval_s: u64) -> anyhow::Result<()> {
    let client = Client::builder().timeout(Duration::from_secs(3)).build()?;
    let ollama_url = "http://127.0.0.1:11434/api/tags";
    let core_url = format!("http://127.0.0.1:{port}/api/v1/health");
    let flag_path = data_dir.join("reload_requested.json");
    let mut ollama_bo = BackoffTracker::new(5, 120);
    let mut core_bo = BackoffTracker::new(3, 90);
    let mut managed_child: Option<Child> = None;

    tracing::info!("sprite-rs supervisor active | root={} | port={port} | interval={interval_s}s", workspace_root.display());

    loop {
        let now = Instant::now();
        if let Some(req) = consume_reload_flag(&flag_path) {
            tracing::info!("verified self-heal reload requested: {} ({})", req.reason, req.path);
            if let Some(mut ch) = managed_child.take() {
                let _ = ch.kill();
                let _ = ch.wait();
            }
            managed_child = spawn_python_core(&workspace_root, port);
            core_bo.record_restart(now);
        }

        if endpoint_ok(&client, ollama_url).await {
            ollama_bo.record_healthy();
        } else if ollama_bo.can_restart_now(now) {
            tracing::warn!("ollama unreachable; starting GPU-0 instance");
            let _ = spawn_ollama_gpu0();
            ollama_bo.record_restart(now);
        }

        if endpoint_ok(&client, &core_url).await {
            core_bo.record_healthy();
        } else if core_bo.can_restart_now(now) {
            tracing::warn!("python core unreachable on :{port}; starting worker");
            managed_child = spawn_python_core(&workspace_root, port);
            core_bo.record_restart(now);
        }

        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(interval_s.max(2))) => {}
            _ = tokio::signal::ctrl_c() => {
                tracing::info!("supervisor shutting down");
                break;
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backoff_scales_and_resets_when_healthy() {
        let t0 = Instant::now();
        let mut bo = BackoffTracker::new(2, 16);
        assert!(bo.can_restart_now(t0));
        bo.record_restart(t0);
        assert_eq!(bo.delay_secs(), 4);
        assert!(!bo.can_restart_now(t0 + Duration::from_secs(2)));
        assert!(bo.can_restart_now(t0 + Duration::from_secs(5)));
        bo.record_healthy();
        assert_eq!(bo.delay_secs(), 2);
    }

    #[test]
    fn reload_flag_is_consumed_once() {
        let path = std::env::temp_dir().join(format!("sprite_reload_{}.json", std::process::id()));
        std::fs::write(&path, r#"{"reason":"verified","path":"01_core/demo.py"}"#).expect("write");
        let got = consume_reload_flag(&path).expect("consumed");
        assert_eq!(got.path, "01_core/demo.py");
        assert!(consume_reload_flag(&path).is_none());
    }

    #[tokio::test]
    async fn run_supervisor_once_reports_diagnostics_without_consuming_flag() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind ephemeral port");
        let unused_port = listener.local_addr().expect("local addr").port();
        drop(listener);

        let temp_dir = std::env::temp_dir().join(format!("sprite_sup_once_{}", std::process::id()));
        std::fs::create_dir_all(&temp_dir).expect("mkdir");
        let flag_path = temp_dir.join("reload_requested.json");
        let _ = std::fs::remove_file(&flag_path);

        let report_no_flag = run_supervisor_once(temp_dir.clone(), temp_dir.clone(), unused_port)
            .await
            .expect("once without flag");
        assert_eq!(report_no_flag["ok"], serde_json::json!(true));
        assert_eq!(report_no_flag["port"], serde_json::json!(unused_port));
        assert_eq!(report_no_flag["workspace_root"], serde_json::json!(temp_dir));
        assert!(report_no_flag["ollama_ok"].is_boolean());
        assert_eq!(report_no_flag["core_ok"], serde_json::json!(false));
        assert_eq!(report_no_flag["reload_pending"], serde_json::json!(false));

        std::fs::write(&flag_path, r#"{"reason":"test","path":"demo.py"}"#).expect("write flag");
        let report_with_flag = run_supervisor_once(temp_dir.clone(), temp_dir.clone(), unused_port)
            .await
            .expect("once with flag");
        assert_eq!(report_with_flag["reload_pending"], serde_json::json!(true));
        assert!(flag_path.is_file(), "run_supervisor_once must not consume reload flag");

        let _ = std::fs::remove_dir_all(&temp_dir);
    }
}
