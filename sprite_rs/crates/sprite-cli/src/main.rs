//! `sprite-rs` — unified native Rust CLI, loopback API/HUD server, and stdio MCP server.

mod mcp;
mod server;
mod supervisor;

use clap::{Parser, Subcommand};
use serde_json::json;
use server::AppState;
use sprite_core::{load_settings, read_telemetry, EventBus};
use sprite_memory::{ChatMessage, ThreeTierMemory};
use sprite_models::{ModelRouter, VaultReader};
use sprite_ring::SpriteRing;
use sprite_security::KillSwitch;
use sprite_tools::{execute_organize, list_vendor_repos, open_app, undo_organize};
use std::collections::HashMap;
use std::io::{self, BufRead, Write};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use tracing_subscriber::EnvFilter;
use uuid::Uuid;

#[derive(Parser)]
#[command(name = "sprite-rs", version, about = "S.P.R.I.T.E. native Rust personal AI core")]
struct Cli {
    /// Override workspace root directory (auto-detected by default).
    #[arg(long)]
    root: Option<PathBuf>,

    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Verify vault key counts (redacted), Ollama health, repos, and indexed skills.
    Doctor,
    /// Print RTX 3050 VRAM, RAM, CPU, disk, and top memory processes.
    Telemetry,
    /// List all cloned vendor repositories in 13_vendor_reference/.
    Repos,
    /// List indexed SKILL.md entries from 11_skills_registry/.
    Skills,
    /// Launch a desktop app or protocol URI safely without shell interpolation.
    Open { app: String },
    /// Ask S.P.R.I.T.E. a single question using Ollama (or cloud key failover).
    Ask {
        prompt: String,
        #[arg(long)]
        cloud: bool,
    },
    /// Interactive terminal chat REPL backed by 3-tier memory and failover routing.
    Chat {
        #[arg(long)]
        cloud: bool,
    },
    /// Search the web via Tavily / Brave key pools.
    Search {
        query: String,
        #[arg(long, default_value_t = 5)]
        limit: usize,
    },
    /// Ring the owner via SpriteRing (<=140 chars, 6/hr cap, DND aware).
    Ring { reason: String },
    /// Save a persistent owner message via SpriteRing.
    Message { text: String },
    /// Add custom speech recognition words to SpriteRing (max 40).
    Words { words: Vec<String> },
    /// Show open SpriteRing call requests.
    Requests,
    /// Organize files in a folder by extension with an undo log.
    Organize { folder: PathBuf },
    /// Revert the most recent folder organization batch.
    UndoOrganize,
    /// Start the loopback-only HTTP + WebSocket API server and HUD static host.
    Serve {
        #[arg(long)]
        port: Option<u16>,
    },
    /// Lightweight supervisor daemon keeping Ollama GPU-0 and Python core alive (+ self-heal reloads).
    Supervise {
        #[arg(long, default_value_t = 8000)]
        port: u16,
        #[arg(long, default_value_t = 8)]
        interval: u64,
        /// Run a single non-spawning health check pass and print JSON diagnostics.
        #[arg(long)]
        once: bool,
    },
    /// Run the pure-Rust stdio JSON-RPC 2.0 MCP server.
    Mcp,
}

fn build_state(explicit_root: Option<&std::path::Path>) -> anyhow::Result<Arc<AppState>> {
    let cfg = load_settings(explicit_root);
    let env_file = cfg.workspace_root.join(".env");
    if env_file.is_file() {
        let _ = dotenvy::from_path(&env_file);
    }
    let vault = VaultReader::new(cfg.data_dir.join("vault"));
    let db_path = cfg.data_dir.join("sprite_rs_memory.db");
    let memory = ThreeTierMemory::open(&db_path, cfg.max_l1_messages)
        .map_err(|e| anyhow::anyhow!("failed to open memory db {}: {e}", db_path.display()))?;
    let _ = memory.index_skills_dir(&cfg.skills_dir);

    let events = EventBus::new(128);
    let router = ModelRouter::new(
        vault.clone(),
        cfg.ollama_host.clone(),
        cfg.ollama_model.clone(),
        cfg.ollama_num_ctx,
        cfg.ollama_keep_alive.clone(),
    );
    let twring_token = vault.get_secret("TWRING_TOKEN").map(|z| z.to_string());
    let ring = SpriteRing::new(&cfg.data_dir, twring_token, events.clone());

    Ok(Arc::new(AppState {
        cfg,
        events,
        memory,
        router,
        ring,
        kill: Mutex::new(KillSwitch::new()),
        proposals: Mutex::new(HashMap::new()),
        session_token: Uuid::new_v4().simple().to_string(),
    }))
}

fn print_json<T: serde::Serialize>(value: &T) -> anyhow::Result<()> {
    println!("{}", serde_json::to_string_pretty(value)?);
    Ok(())
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info"));
    tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_writer(io::stderr)
        .init();

    let cli = Cli::parse();
    let state = build_state(cli.root.as_deref())?;
    let undo_log = state.cfg.data_dir.join("sprite_rs_organize_log.json");

    match cli.command {
        Commands::Doctor => {
            let ollama = state.router.ollama_health().await;
            let report = json!({
                "ok": true,
                "engine": "sprite-rs",
                "version": env!("CARGO_PKG_VERSION"),
                "workspace_root": state.cfg.workspace_root,
                "bind_host": state.cfg.bind_host,
                "hot_load_unsigned_code": state.cfg.allow_hot_load_unsigned_code,
                "ollama": ollama,
                "services": state.router.service_status(),
                "repos_count": list_vendor_repos(&state.cfg.vendor_dir).len(),
                "skills_count": state.memory.list_skills().len(),
                "twring": state.ring.status(),
            });
            print_json(&report)?;
        }
        Commands::Telemetry => print_json(&read_telemetry())?,
        Commands::Repos => {
            let repos = list_vendor_repos(&state.cfg.vendor_dir);
            print_json(&json!({"ok": true, "count": repos.len(), "repos": repos}))?;
        }
        Commands::Skills => {
            let skills = state.memory.list_skills();
            print_json(&json!({"ok": true, "count": skills.len(), "skills": skills}))?;
        }
        Commands::Open { app } => print_json(&open_app(&app))?,
        Commands::Ask { prompt, cloud } => {
            let messages = vec![
                ChatMessage {
                    role: "system".to_string(),
                    content: "You are S.P.R.I.T.E., a concise local-first Spider-Protocol personal assistant.".to_string(),
                },
                ChatMessage {
                    role: "user".to_string(),
                    content: prompt,
                },
            ];
            let reply = state
                .router
                .chat(&messages, cloud)
                .await
                .map_err(|e| anyhow::anyhow!(e))?;
            print_json(&reply)?;
        }
        Commands::Chat { cloud } => run_chat_repl(state, cloud).await?,
        Commands::Search { query, limit } => {
            print_json(&state.router.web_search(&query, limit).await)?;
        }
        Commands::Ring { reason } => print_json(&state.ring.ring_owner(&reason).await)?,
        Commands::Message { text } => print_json(&state.ring.message_owner(&text))?,
        Commands::Words { words } => print_json(&state.ring.add_words(&words))?,
        Commands::Requests => print_json(&state.ring.list_requests())?,
        Commands::Organize { folder } => {
            let res = execute_organize(&folder, &undo_log).map_err(|e| anyhow::anyhow!(e))?;
            print_json(&res)?;
        }
        Commands::UndoOrganize => {
            let res = undo_organize(&undo_log).map_err(|e| anyhow::anyhow!(e))?;
            print_json(&res)?;
        }
        Commands::Serve { port } => {
            let p = port.unwrap_or(state.cfg.port);
            server::run_server(state, p).await?;
        }
        Commands::Supervise { port, interval, once } => {
            if once {
                let report = supervisor::run_supervisor_once(
                    state.cfg.workspace_root.clone(),
                    state.cfg.data_dir.clone(),
                    port,
                )
                .await?;
                print_json(&report)?;
            } else {
                supervisor::run_supervisor(
                    state.cfg.workspace_root.clone(),
                    state.cfg.data_dir.clone(),
                    port,
                    interval,
                )
                .await?;
            }
        }
        Commands::Mcp => mcp::run_mcp_stdio(state).await?,
    }
    Ok(())
}

async fn run_chat_repl(state: Arc<AppState>, prefer_cloud: bool) -> anyhow::Result<()> {
    eprintln!(
        "S.P.R.I.T.E. Rust core ready | model={} | repos={} | skills={}",
        state.cfg.ollama_model,
        list_vendor_repos(&state.cfg.vendor_dir).len(),
        state.memory.list_skills().len()
    );
    let stdin = io::stdin();
    let mut stdout = io::stdout();
    loop {
        write!(stdout, "Sprite(rs) > ")?;
        stdout.flush()?;
        let mut line = String::new();
        if stdin.lock().read_line(&mut line)? == 0 {
            break;
        }
        let text = line.trim();
        if text.is_empty() {
            continue;
        }
        if matches!(text.to_ascii_lowercase().as_str(), "exit" | "quit") {
            break;
        }
        state.memory.push_l1("user", text.to_string());
        let mut messages = vec![ChatMessage {
            role: "system".to_string(),
            content: "You are S.P.R.I.T.E., a concise local-first Spider-Protocol personal assistant.".to_string(),
        }];
        messages.extend(state.memory.recent_l1());
        match state.router.chat(&messages, prefer_cloud).await {
            Ok(reply) => {
                state.memory.push_l1("assistant", reply.content.clone());
                println!("[{}:{}] {}", reply.provider, reply.model, reply.content);
            }
            Err(e) => eprintln!("Error: {e}"),
        }
    }
    Ok(())
}
