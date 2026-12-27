//! `sprite-memory` — 3-tier persistent memory (L1 ring buffer + L2 SQLite FTS5 + L3 audit & skills).

pub mod store;

pub use store::{AuditEntry, ChatMessage, FactRecord, SkillMeta, ThreeTierMemory};
