PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS facts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 1.0,
    source TEXT NOT NULL,
    source_trust TEXT NOT NULL DEFAULT 'user',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, category, key)
);

CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
    key, value, category, content='facts', content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
    INSERT INTO facts_fts(rowid, key, value, category) VALUES (new.rowid, new.key, new.value, new.category);
END;

CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
    INSERT INTO facts_fts(facts_fts, rowid, key, value, category) VALUES ('delete', old.rowid, old.key, old.value, old.category);
END;

CREATE TABLE IF NOT EXISTS kg_edges (
    id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    predicate TEXT NOT NULL,
    object TEXT NOT NULL,
    source_doc TEXT,
    weight REAL NOT NULL DEFAULT 1.0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id TEXT PRIMARY KEY,
    proposal_id TEXT,
    tool_name TEXT NOT NULL,
    risk_tier INTEGER NOT NULL,
    decision TEXT NOT NULL,
    args_sha256 TEXT,
    redacted_result TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS doc_chunks (
    id TEXT PRIMARY KEY,
    source_doc TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    text TEXT NOT NULL,
    source_trust TEXT NOT NULL DEFAULT 'untrusted_doc',
    vector_json TEXT,
    created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS doc_chunks_fts USING fts5(
    source_doc, text, content='doc_chunks', content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS doc_chunks_ai AFTER INSERT ON doc_chunks BEGIN
    INSERT INTO doc_chunks_fts(rowid, source_doc, text) VALUES (new.rowid, new.source_doc, new.text);
END;

CREATE TABLE IF NOT EXISTS skill_index (
    skill_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    domain TEXT NOT NULL,
    trigger_summary TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    trust_level TEXT NOT NULL DEFAULT 'bundled',
    token_estimate INTEGER NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS skill_fts USING fts5(
    name, domain, trigger_summary, content='skill_index', content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS skill_ai AFTER INSERT ON skill_index BEGIN
    INSERT INTO skill_fts(rowid, name, domain, trigger_summary) VALUES (new.rowid, new.name, new.domain, new.trigger_summary);
END;

CREATE TRIGGER IF NOT EXISTS skill_ad AFTER DELETE ON skill_index BEGIN
    INSERT INTO skill_fts(skill_fts, rowid, name, domain, trigger_summary) VALUES ('delete', old.rowid, old.name, old.domain, old.trigger_summary);
END;
