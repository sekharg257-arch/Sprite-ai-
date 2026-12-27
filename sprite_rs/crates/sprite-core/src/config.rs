use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SpriteSettings {
    pub workspace_root: PathBuf,
    pub data_dir: PathBuf,
    pub skills_dir: PathBuf,
    pub vendor_dir: PathBuf,
    pub hud_dist_dir: PathBuf,
    pub bind_host: String,
    pub port: u16,
    pub ollama_host: String,
    pub ollama_model: String,
    pub ollama_num_ctx: u32,
    pub ollama_keep_alive: String,
    pub routing_mode: String,
    pub max_l1_messages: usize,
    pub max_active_skills: usize,
    pub allow_hot_load_unsigned_code: bool,
    pub moto_g85_adb_enabled: bool,
}

impl Default for SpriteSettings {
    fn default() -> Self {
        let root = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
        let data_dir = root.join("data");
        Self {
            skills_dir: root.join("11_skills_registry"),
            vendor_dir: root.join("13_vendor_reference"),
            hud_dist_dir: root.join("10_ui_hud").join("dist"),
            data_dir,
            workspace_root: root,
            bind_host: "127.0.0.1".to_string(),
            port: 8000,
            ollama_host: "http://127.0.0.1:11434".to_string(),
            ollama_model: "qwen3.5:2b".to_string(),
            ollama_num_ctx: 4096,
            ollama_keep_alive: "3m".to_string(),
            routing_mode: "hybrid".to_string(),
            max_l1_messages: 20,
            max_active_skills: 12,
            allow_hot_load_unsigned_code: false,
            moto_g85_adb_enabled: false,
        }
    }
}

/// Resolve workspace root (walks up from cwd/exe looking for `11_skills_registry` or `13_vendor_reference`).
pub fn detect_workspace_root(explicit: Option<&Path>) -> PathBuf {
    if let Some(p) = explicit {
        return p.to_path_buf();
    }
    if let Ok(cwd) = std::env::current_dir() {
        for ancestor in cwd.ancestors() {
            if ancestor.join("11_skills_registry").is_dir()
                || ancestor.join("13_vendor_reference").is_dir()
            {
                return ancestor.to_path_buf();
            }
        }
    }
    let fallback = PathBuf::from(r"C:\SpriteAssistant");
    if fallback.is_dir() {
        return fallback;
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn load_settings(explicit_root: Option<&Path>) -> SpriteSettings {
    let root = detect_workspace_root(explicit_root);
    let mut cfg = SpriteSettings {
        skills_dir: root.join("11_skills_registry"),
        vendor_dir: root.join("13_vendor_reference"),
        hud_dist_dir: root.join("10_ui_hud").join("dist"),
        data_dir: root.join("data"),
        workspace_root: root.clone(),
        ..SpriteSettings::default()
    };

    if let Ok(val) = std::env::var("OLLAMA_HOST") {
        if !val.trim().is_empty() {
            cfg.ollama_host = val.trim().to_string();
        }
    }
    if let Ok(val) = std::env::var("OLLAMA_MODEL") {
        if !val.trim().is_empty() {
            cfg.ollama_model = val.trim().to_string();
        }
    }
    if let Ok(val) = std::env::var("ENABLE_MOTO_G85_ADB") {
        cfg.moto_g85_adb_enabled = matches!(val.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on");
    }

    let toml_path = root.join("01_core").join("sprite_core").join("config.toml");
    if let Ok(raw) = std::fs::read_to_string(&toml_path) {
        if let Ok(doc) = raw.parse::<toml::Value>() {
            if let Some(port) = doc.get("server").and_then(|s| s.get("port")).and_then(|v| v.as_integer()) {
                if (1..=65535).contains(&port) {
                    cfg.port = port as u16;
                }
            }
            if let Some(mode) = doc.get("routing").and_then(|s| s.get("mode")).and_then(|v| v.as_str()) {
                cfg.routing_mode = mode.to_string();
            }
        }
    }

    // Security invariant: never allow silent unsigned Python hot-loading
    cfg.allow_hot_load_unsigned_code = false;
    cfg.bind_host = "127.0.0.1".to_string();
    cfg
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn enforces_loopback_and_blocks_hot_load() {
        let cfg = load_settings(Some(Path::new(".")));
        assert_eq!(cfg.bind_host, "127.0.0.1");
        assert!(!cfg.allow_hot_load_unsigned_code);
    }
}
