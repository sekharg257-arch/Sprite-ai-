use chrono::Utc;
use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};
use sprite_security::redact_secrets;
use std::collections::VecDeque;
use std::path::Path;
use std::sync::{Arc, Mutex};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatMessage {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FactRecord {
    pub id: i64,
    pub category: String,
    pub key: String,
    pub value: String,
    pub source: String,
    pub updated_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AuditEntry {
    pub id: i64,
    pub tool_name: String,
    pub risk_tier: i64,
    pub status: String,
    pub detail: String,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillMeta {
    pub name: String,
    pub domain: String,
    pub description: String,
    pub path: String,
}

/// 3-Tier persistent memory: L1 RAM ring buffer + L2 SQLite FTS5 facts + L3 audit/skills index.
#[derive(Clone)]
pub struct ThreeTierMemory {
    conn: Arc<Mutex<Connection>>,
    l1: Arc<Mutex<VecDeque<ChatMessage>>>,
    max_l1: usize,
}

impl ThreeTierMemory {
    pub fn open(db_path: &Path, max_l1: usize) -> Result<Self, String> {
        if let Some(parent) = db_path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        let conn = Connection::open(db_path).map_err(|e| e.to_string())?;
        Self::init_schema(&conn)?;
        Ok(Self {
            conn: Arc::new(Mutex::new(conn)),
            l1: Arc::new(Mutex::new(VecDeque::with_capacity(max_l1.max(4)))),
            max_l1: max_l1.max(4),
        })
    }

    pub fn open_in_memory(max_l1: usize) -> Result<Self, String> {
        let conn = Connection::open_in_memory().map_err(|e| e.to_string())?;
        Self::init_schema(&conn)?;
        Ok(Self {
            conn: Arc::new(Mutex::new(conn)),
            l1: Arc::new(Mutex::new(VecDeque::with_capacity(max_l1.max(4)))),
            max_l1: max_l1.max(4),
        })
    }

    fn init_schema(conn: &Connection) -> Result<(), String> {
        conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                key TEXT NOT NULL UNIQUE,
                value TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'user',
                updated_at TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(key, value, category, content='facts', content_rowid='id');
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tool_name TEXT NOT NULL,
                risk_tier INTEGER NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS skills (
                path TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                domain TEXT NOT NULL,
                description TEXT NOT NULL
            );",
        )
        .map_err(|e| e.to_string())
    }

    pub fn push_l1(&self, role: impl Into<String>, content: impl Into<String>) {
        let cleaned = redact_secrets(&content.into());
        if let Ok(mut buf) = self.l1.lock() {
            while buf.len() >= self.max_l1 {
                buf.pop_front();
            }
            buf.push_back(ChatMessage {
                role: role.into(),
                content: cleaned,
            });
        }
    }

    pub fn recent_l1(&self) -> Vec<ChatMessage> {
        self.l1
            .lock()
            .map(|b| b.iter().cloned().collect())
            .unwrap_or_default()
    }

    pub fn remember_fact(&self, category: &str, key: &str, value: &str, source: &str) -> Result<(), String> {
        let safe_val = redact_secrets(value);
        let now = Utc::now().to_rfc3339();
        let conn = self.conn.lock().map_err(|_| "db mutex poisoned".to_string())?;
        conn.execute(
            "INSERT INTO facts (category, key, value, source, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(key) DO UPDATE SET
               category = excluded.category,
               value = excluded.value,
               source = excluded.source,
               updated_at = excluded.updated_at",
            params![category, key, safe_val, source, now],
        )
        .map_err(|e| e.to_string())?;
        let _ = conn.execute("INSERT INTO facts_fts(facts_fts) VALUES('rebuild')", []);
        Ok(())
    }

    pub fn search_facts(&self, query: &str, limit: usize) -> Vec<FactRecord> {
        let Ok(conn) = self.conn.lock() else {
            return Vec::new();
        };
        let q = query.trim();
        let lim = limit.clamp(1, 50) as i64;
        if q.is_empty() {
            let Ok(mut stmt) = conn.prepare(
                "SELECT id, category, key, value, source, updated_at FROM facts ORDER BY id DESC LIMIT ?1",
            ) else {
                return Vec::new();
            };
            return stmt
                .query_map(params![lim], |row| {
                    Ok(FactRecord {
                        id: row.get(0)?,
                        category: row.get(1)?,
                        key: row.get(2)?,
                        value: row.get(3)?,
                        source: row.get(4)?,
                        updated_at: row.get(5)?,
                    })
                })
                .ok()
                .map(|rows| rows.filter_map(Result::ok).collect())
                .unwrap_or_default();
        }
        let like = format!("%{q}%");
        let Ok(mut stmt) = conn.prepare(
            "SELECT id, category, key, value, source, updated_at FROM facts
             WHERE key LIKE ?1 OR value LIKE ?1 OR category LIKE ?1
             ORDER BY id DESC LIMIT ?2",
        ) else {
            return Vec::new();
        };
        stmt.query_map(params![like, lim], |row| {
            Ok(FactRecord {
                id: row.get(0)?,
                category: row.get(1)?,
                key: row.get(2)?,
                value: row.get(3)?,
                source: row.get(4)?,
                updated_at: row.get(5)?,
            })
        })
        .ok()
        .map(|rows| rows.filter_map(Result::ok).collect())
        .unwrap_or_default()
    }

    pub fn log_audit(&self, tool_name: &str, risk_tier: u8, status: &str, detail: &str) {
        let now = Utc::now().to_rfc3339();
        let safe = redact_secrets(detail);
        if let Ok(conn) = self.conn.lock() {
            let _ = conn.execute(
                "INSERT INTO audit_log (tool_name, risk_tier, status, detail, created_at) VALUES (?1, ?2, ?3, ?4, ?5)",
                params![tool_name, risk_tier as i64, status, safe, now],
            );
        }
    }

    pub fn recent_audit(&self, limit: usize) -> Vec<AuditEntry> {
        let Ok(conn) = self.conn.lock() else {
            return Vec::new();
        };
        let lim = limit.clamp(1, 100) as i64;
        let Ok(mut stmt) = conn.prepare(
            "SELECT id, tool_name, risk_tier, status, detail, created_at FROM audit_log ORDER BY id DESC LIMIT ?1",
        ) else {
            return Vec::new();
        };
        stmt.query_map(params![lim], |row| {
            Ok(AuditEntry {
                id: row.get(0)?,
                tool_name: row.get(1)?,
                risk_tier: row.get(2)?,
                status: row.get(3)?,
                detail: row.get(4)?,
                created_at: row.get(5)?,
            })
        })
        .ok()
        .map(|rows| rows.filter_map(Result::ok).collect())
        .unwrap_or_default()
    }

    /// Recursively index every `SKILL.md` inside `11_skills_registry/*/*/SKILL.md`.
    pub fn index_skills_dir(&self, skills_root: &Path) -> usize {
        if !skills_root.is_dir() {
            return 0;
        }
        let mut count = 0usize;
        let Ok(domains) = std::fs::read_dir(skills_root) else {
            return 0;
        };
        let Ok(conn) = self.conn.lock() else {
            return 0;
        };
        for dom in domains.flatten() {
            let dom_path = dom.path();
            if !dom_path.is_dir() {
                continue;
            }
            let domain = dom.file_name().to_string_lossy().into_owned();
            if domain == "sprite_skills" {
                continue;
            }
            let Ok(entries) = std::fs::read_dir(&dom_path) else {
                continue;
            };
            for entry in entries.flatten() {
                let skill_md = entry.path().join("SKILL.md");
                if !skill_md.is_file() {
                    continue;
                }
                let raw = std::fs::read_to_string(&skill_md).unwrap_or_default();
                let (name, desc) = parse_skill_frontmatter(&raw, &entry.file_name().to_string_lossy());
                let res = conn.execute(
                    "INSERT INTO skills (path, name, domain, description) VALUES (?1, ?2, ?3, ?4)
                     ON CONFLICT(path) DO UPDATE SET name = excluded.name, domain = excluded.domain, description = excluded.description",
                    params![skill_md.to_string_lossy().into_owned(), name, domain, desc],
                );
                if res.is_ok() {
                    count += 1;
                }
            }
        }
        count
    }

    pub fn list_skills(&self) -> Vec<SkillMeta> {
        let Ok(conn) = self.conn.lock() else {
            return Vec::new();
        };
        let Ok(mut stmt) = conn.prepare("SELECT name, domain, description, path FROM skills ORDER BY domain, name") else {
            return Vec::new();
        };
        stmt.query_map([], |row| {
            Ok(SkillMeta {
                name: row.get(0)?,
                domain: row.get(1)?,
                description: row.get(2)?,
                path: row.get(3)?,
            })
        })
        .ok()
        .map(|rows| rows.filter_map(Result::ok).collect())
        .unwrap_or_default()
    }
}

fn parse_skill_frontmatter(raw: &str, fallback_name: &str) -> (String, String) {
    let mut name = fallback_name.to_string();
    let mut desc = String::new();
    if let Some(rest) = raw.strip_prefix("---") {
        if let Some(end) = rest.find("---") {
            for line in rest[..end].lines() {
                let trimmed = line.trim();
                if let Some(v) = trimmed.strip_prefix("name:") {
                    let val = v.trim().trim_matches('"').trim_matches('\'');
                    if !val.is_empty() {
                        name = val.to_string();
                    }
                } else if let Some(v) = trimmed.strip_prefix("description:") {
                    desc = v.trim().trim_matches('"').trim_matches('\'').to_string();
                }
            }
        }
    }
    (name, desc)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stores_facts_redacts_and_logs_audit() {
        let mem = ThreeTierMemory::open_in_memory(6).expect("in-memory db");
        let fake = ["sk-", "TestSecretValue1234567890123"].concat();
        mem.remember_fact("prefs", "api_note", &format!("key {fake}"), "test").expect("remember");
        let found = mem.search_facts("api_note", 5);
        assert_eq!(found.len(), 1);
        assert!(!found[0].value.contains(&fake));
        mem.log_audit("open_app", 1, "ok", "opened notepad");
        assert_eq!(mem.recent_audit(5).len(), 1);
    }
}
