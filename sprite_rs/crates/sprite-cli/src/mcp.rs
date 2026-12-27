//! Pure-Rust stdio JSON-RPC 2.0 MCP server exposing Sprite tools to any MCP client.

use crate::server::AppState;
use serde_json::{json, Value};
use sprite_core::read_telemetry;
use sprite_tools::{list_vendor_repos, open_app};
use std::io::{self, BufRead, Write};
use std::sync::Arc;

pub async fn run_mcp_stdio(state: Arc<AppState>) -> anyhow::Result<()> {
    let stdin = io::stdin();
    let mut stdout = io::stdout();
    let tools = json!([
        {"name": "sprite_telemetry", "description": "Read RTX 3050 VRAM, RAM, CPU, and disk telemetry", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "sprite_repos", "description": "List all cloned GitHub repositories in 13_vendor_reference/", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "sprite_open_app", "description": "Launch a Windows desktop app or protocol URI safely", "inputSchema": {"type": "object", "properties": {"app_name": {"type": "string"}}, "required": ["app_name"]}},
        {"name": "twring_status", "description": "Read SpriteRing status (DND, 6/hr cap, words, call requests)", "inputSchema": {"type": "object", "properties": {}}},
        {"name": "twring_ring_owner", "description": "Ring owner with <=140-char spoken reason", "inputSchema": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]}},
        {"name": "twring_message_owner", "description": "Save a persistent owner message", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
        {"name": "twring_add_words", "description": "Add custom speech recognition words (max 40)", "inputSchema": {"type": "object", "properties": {"words": {"type": "array", "items": {"type": "string"}}}, "required": ["words"]}},
    ]);

    for line in stdin.lock().lines() {
        let raw = line?;
        let Ok(req) = serde_json::from_str::<Value>(&raw) else {
            let err = json!({"jsonrpc": "2.0", "id": null, "error": {"code": -32700, "message": "Invalid JSON"}});
            writeln!(stdout, "{err}")?;
            stdout.flush()?;
            continue;
        };
        let method = req.get("method").and_then(|v| v.as_str()).unwrap_or("");
        if method == "notifications/initialized" || req.get("id").is_none() {
            continue;
        }
        let id = req.get("id").cloned().unwrap_or(Value::Null);
        let resp = match method {
            "initialize" => json!({
                "jsonrpc": "2.0", "id": id,
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "sprite-rs", "version": env!("CARGO_PKG_VERSION")}
                }
            }),
            "ping" => json!({"jsonrpc": "2.0", "id": id, "result": {}}),
            "tools/list" => json!({"jsonrpc": "2.0", "id": id, "result": {"tools": tools}}),
            "tools/call" => {
                let name = req.pointer("/params/name").and_then(|v| v.as_str()).unwrap_or("");
                let args = req.pointer("/params/arguments").cloned().unwrap_or_else(|| json!({}));
                let out = match name {
                    "sprite_telemetry" => serde_json::to_value(read_telemetry()).unwrap_or_else(|_| json!({})),
                    "sprite_repos" => serde_json::to_value(list_vendor_repos(&state.cfg.vendor_dir)).unwrap_or_else(|_| json!([])),
                    "sprite_open_app" => open_app(args.get("app_name").and_then(|v| v.as_str()).unwrap_or("")),
                    "twring_status" => state.ring.status(),
                    "twring_ring_owner" => state.ring.ring_owner(args.get("reason").and_then(|v| v.as_str()).unwrap_or("")).await,
                    "twring_message_owner" => state.ring.message_owner(args.get("text").and_then(|v| v.as_str()).unwrap_or("")),
                    "twring_add_words" => {
                        let words: Vec<String> = args
                            .get("words")
                            .and_then(|v| v.as_array())
                            .map(|a| a.iter().filter_map(|x| x.as_str().map(str::to_string)).collect())
                            .unwrap_or_default();
                        state.ring.add_words(&words)
                    }
                    _ => json!({"ok": false, "error": format!("unknown_tool:{name}")}),
                };
                json!({"jsonrpc": "2.0", "id": id, "result": {"content": [{"type": "text", "text": out.to_string()}]}})
            }
            _ => json!({"jsonrpc": "2.0", "id": id, "error": {"code": -32601, "message": "Method not found"}}),
        };
        writeln!(stdout, "{resp}")?;
        stdout.flush()?;
    }
    Ok(())
}
