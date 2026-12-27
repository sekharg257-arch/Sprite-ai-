//! `sprite-tools` — native Windows app launching, 67-repo scanner, reversible file organizer,
//! and shared `contacts.json` lookup (zero `shell=True`, zero `cmd /c`).

use chrono::Utc;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Command;
use uuid::Uuid;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RepoInfo {
    pub name: String,
    pub path: String,
    pub license_isolated: bool,
}

pub fn list_vendor_repos(vendor_dir: &Path) -> Vec<RepoInfo> {
    let Ok(entries) = std::fs::read_dir(vendor_dir) else {
        return Vec::new();
    };
    let isolated = ["openviking", "agentmemory", "openedai-speech"];
    let mut repos: Vec<RepoInfo> = entries
        .flatten()
        .filter(|e| e.path().is_dir())
        .map(|e| {
            let name = e.file_name().to_string_lossy().into_owned();
            let low = name.to_ascii_lowercase();
            RepoInfo {
                name,
                path: e.path().to_string_lossy().into_owned(),
                license_isolated: isolated.contains(&low.as_str()),
            }
        })
        .collect();
    repos.sort_by_key(|a| a.name.to_ascii_lowercase());
    repos
}

pub fn open_app(app_name: &str) -> Value {
    let raw = app_name.trim().to_ascii_lowercase();
    let canonical = match raw.as_str() {
        "whatapp" | "watsapp" | "whats app" | "whatsapp desktop" | "whatsapp app" | "whatsapp messenger" => "whatsapp",
        "calc" => "calculator",
        "vs code" | "code" => "vscode",
        "files" | "file explorer" | "my computer" => "explorer",
        "cmd" => "terminal",
        other => other,
    };

    let launch_result = match canonical {
        "whatsapp" => launch_uri("whatsapp:"),
        "settings" => launch_uri("ms-settings:"),
        "camera" => launch_uri("microsoft.windows.camera:"),
        "phone link" => launch_uri("ms-phone:"),
        "notepad" => launch_exe("notepad.exe"),
        "calculator" => launch_exe("calc.exe"),
        "explorer" => launch_exe("explorer.exe"),
        "terminal" => launch_exe("wt.exe"),
        "task manager" | "taskmgr" => launch_exe("taskmgr.exe"),
        "paint" => launch_exe("mspaint.exe"),
        "chrome" | "google chrome" => launch_exe("chrome.exe"),
        "edge" | "microsoft edge" => launch_exe("msedge.exe"),
        "vscode" => launch_exe("code"),
        _ => return json!({"ok": false, "error": format!("app_not_found:{canonical}")}),
    };
    match launch_result {
        Ok(()) => json!({"ok": true, "launched": canonical}),
        Err(e) => json!({"ok": false, "error": e}),
    }
}

fn launch_exe(exe: &str) -> Result<(), String> {
    Command::new(exe).spawn().map(|_| ()).map_err(|e| e.to_string())
}

#[cfg(windows)]
fn launch_uri(uri: &str) -> Result<(), String> {
    Command::new("explorer.exe").arg(uri).spawn().map(|_| ()).map_err(|e| e.to_string())
}

#[cfg(not(windows))]
fn launch_uri(uri: &str) -> Result<(), String> {
    Command::new("xdg-open").arg(uri).spawn().map(|_| ()).map_err(|e| e.to_string())
}

fn classify_ext(ext: &str) -> &'static str {
    match ext.to_ascii_lowercase().as_str() {
        "pdf" | "doc" | "docx" | "txt" | "md" | "rtf" | "odt" => "Documents",
        "xls" | "xlsx" | "csv" | "ods" | "tsv" => "Spreadsheets",
        "ppt" | "pptx" | "odp" => "Presentations",
        "png" | "jpg" | "jpeg" | "webp" | "gif" | "bmp" | "svg" => "Images",
        "mp3" | "wav" | "flac" | "m4a" | "aac" | "ogg" => "Audio",
        "mp4" | "mkv" | "avi" | "mov" | "webm" | "wmv" => "Video",
        "zip" | "rar" | "7z" | "tar" | "gz" | "bz2" => "Archives",
        "py" | "rs" | "ts" | "tsx" | "js" | "jsx" | "json" | "yaml" | "yml" | "toml" | "html" | "css" | "sql" | "ps1" => "Code",
        "exe" | "msi" | "msix" | "appx" => "Installers",
        _ => "Other",
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MoveRecord {
    pub from: String,
    pub to: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OrganizeBatch {
    pub batch_id: String,
    pub timestamp: String,
    pub moves: Vec<MoveRecord>,
}

pub fn preview_organize(folder: &Path) -> Result<Vec<MoveRecord>, String> {
    if !folder.is_dir() {
        return Err(format!("folder_not_found:{}", folder.display()));
    }
    let mut plan = Vec::new();
    let entries = std::fs::read_dir(folder).map_err(|e| e.to_string())?;
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.starts_with('.') || name.to_ascii_lowercase().ends_with(".lnk") {
            continue;
        }
        let ext = path.extension().and_then(|s| s.to_str()).unwrap_or("");
        let cat = classify_ext(ext);
        let dst = folder.join(cat).join(&name);
        plan.push(MoveRecord {
            from: path.to_string_lossy().into_owned(),
            to: dst.to_string_lossy().into_owned(),
        });
    }
    plan.sort_by(|a, b| a.from.cmp(&b.from));
    Ok(plan)
}

fn unique_dest(dest: &Path) -> PathBuf {
    if !dest.exists() {
        return dest.to_path_buf();
    }
    let stem = dest.file_stem().and_then(|s| s.to_str()).unwrap_or("file");
    let ext = dest.extension().and_then(|s| s.to_str()).unwrap_or("");
    let parent = dest.parent().unwrap_or_else(|| Path::new("."));
    for i in 1..10_000 {
        let name = if ext.is_empty() {
            format!("{stem}_{i}")
        } else {
            format!("{stem}_{i}.{ext}")
        };
        let cand = parent.join(name);
        if !cand.exists() {
            return cand;
        }
    }
    dest.to_path_buf()
}

pub fn execute_organize(folder: &Path, undo_log: &Path) -> Result<Value, String> {
    let plan = preview_organize(folder)?;
    let mut moves = Vec::new();
    for item in plan {
        let src = PathBuf::from(&item.from);
        if !src.is_file() {
            continue;
        }
        let dst = unique_dest(Path::new(&item.to));
        if let Some(parent) = dst.parent() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        std::fs::rename(&src, &dst).map_err(|e| e.to_string())?;
        moves.push(MoveRecord {
            from: src.to_string_lossy().into_owned(),
            to: dst.to_string_lossy().into_owned(),
        });
    }
    let batch = OrganizeBatch {
        batch_id: format!("batch-{}", &Uuid::new_v4().simple().to_string()[..8]),
        timestamp: Utc::now().to_rfc3339(),
        moves,
    };
    let mut log: Vec<OrganizeBatch> = std::fs::read_to_string(undo_log)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    let moved_count = batch.moves.len();
    let batch_id = batch.batch_id.clone();
    log.push(batch);
    if let Some(parent) = undo_log.parent() {
        std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    std::fs::write(undo_log, serde_json::to_string_pretty(&log).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    Ok(json!({"ok": true, "moved": moved_count, "batch_id": batch_id, "undo_log": undo_log.to_string_lossy()}))
}

pub fn undo_organize(undo_log: &Path) -> Result<Value, String> {
    let mut log: Vec<OrganizeBatch> = std::fs::read_to_string(undo_log)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    let Some(last) = log.pop() else {
        return Err("undo_log_empty".to_string());
    };
    let mut restored = 0usize;
    let mut skipped = 0usize;
    for rec in last.moves.iter().rev() {
        let cur = Path::new(&rec.to);
        let orig = Path::new(&rec.from);
        if !cur.is_file() || orig.exists() {
            skipped += 1;
            continue;
        }
        if let Some(parent) = orig.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        if std::fs::rename(cur, orig).is_ok() {
            restored += 1;
        } else {
            skipped += 1;
        }
    }
    std::fs::write(undo_log, serde_json::to_string_pretty(&log).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    Ok(json!({"ok": true, "restored": restored, "skipped": skipped, "batch_id": last.batch_id}))
}

pub fn find_contact(contacts_path: &Path, query: &str) -> Option<BTreeMap<String, String>> {
    let raw = std::fs::read_to_string(contacts_path).ok()?;
    let val: Value = serde_json::from_str(&raw).ok()?;
    let arr = val.get("contacts").and_then(|v| v.as_array())?;
    let q = query.trim().to_ascii_lowercase();
    for item in arr {
        let name = item.get("name").and_then(|v| v.as_str()).unwrap_or("");
        let rel = item.get("relation").and_then(|v| v.as_str()).unwrap_or("");
        if name.eq_ignore_ascii_case(&q) || rel.eq_ignore_ascii_case(&q) || name.to_ascii_lowercase().contains(&q) {
            let mut map = BTreeMap::new();
            for k in ["name", "phone", "email", "relation"] {
                map.insert(k.to_string(), item.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string());
            }
            return Some(map);
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn organize_and_undo_round_trip() {
        let dir = std::env::temp_dir().join(format!("sprite_org_{}", Uuid::new_v4().simple()));
        std::fs::create_dir_all(&dir).expect("mkdir");
        let a = dir.join("doc.pdf");
        let b = dir.join("pic.png");
        std::fs::write(&a, b"%PDF").expect("write");
        std::fs::write(&b, b"PNG").expect("write");
        let log = dir.join("undo.json");

        let res = execute_organize(&dir, &log).expect("organize");
        assert_eq!(res["moved"], 2);
        assert!(dir.join("Documents").join("doc.pdf").is_file());
        assert!(dir.join("Images").join("pic.png").is_file());

        let u = undo_organize(&log).expect("undo");
        assert_eq!(u["restored"], 2);
        assert!(a.is_file() && b.is_file());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
