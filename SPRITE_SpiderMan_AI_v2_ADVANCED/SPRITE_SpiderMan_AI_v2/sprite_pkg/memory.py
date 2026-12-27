"""Persistent memory on SQLite: notes, conversation history, preferences, reminders. Thread-safe."""
from __future__ import annotations
import sqlite3, threading, time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

class Memory:
    def __init__(self, db_path: Path | None = None):
        self.path = db_path or (BASE / "sprite_memory.db")
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, text TEXT, ts REAL);
            CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, role TEXT, text TEXT, ts REAL);
            CREATE TABLE IF NOT EXISTS prefs(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY, text TEXT, due REAL, done INTEGER DEFAULT 0);
            """)
            self._conn.commit()

    # notes
    def add_note(self, text): 
        with self._lock: self._conn.execute("INSERT INTO notes(text,ts) VALUES(?,?)", (text, time.time())); self._conn.commit()
    def recent_notes(self, n=5):
        with self._lock: rows = self._conn.execute("SELECT text,ts FROM notes ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        return [r["text"] for r in reversed(rows)]
    def clear_notes(self):
        with self._lock: self._conn.execute("DELETE FROM notes"); self._conn.commit()

    # history / prefs
    def log(self, role, text):
        with self._lock: self._conn.execute("INSERT INTO history(role,text,ts) VALUES(?,?,?)", (role, text, time.time())); self._conn.commit()
    def history(self, n=10):
        with self._lock: rows = self._conn.execute("SELECT role,text FROM history ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        return [{"role": r["role"], "content": r["text"]} for r in reversed(rows)]
    def set_pref(self, k, v):
        with self._lock: self._conn.execute("INSERT INTO prefs VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, str(v))); self._conn.commit()
    def get_pref(self, k, default=None):
        with self._lock: r = self._conn.execute("SELECT value FROM prefs WHERE key=?", (k,)).fetchone()
        return r["value"] if r else default

    # reminders
    def add_reminder(self, text, due_ts):
        with self._lock: cur = self._conn.execute("INSERT INTO reminders(text,due) VALUES(?,?)", (text, due_ts)); self._conn.commit(); return cur.lastrowid
    def due_reminders(self, now=None):
        now = now or time.time()
        with self._lock: rows = self._conn.execute("SELECT * FROM reminders WHERE done=0 AND due<=? ORDER BY due", (now,)).fetchall()
        return [dict(r) for r in rows]
    def pending_reminders(self):
        with self._lock: rows = self._conn.execute("SELECT * FROM reminders WHERE done=0 ORDER BY due").fetchall()
        return [dict(r) for r in rows]
    def complete_reminder(self, rid):
        with self._lock: self._conn.execute("UPDATE reminders SET done=1 WHERE id=?", (rid,)); self._conn.commit()
    def close(self):
        with self._lock: self._conn.close()
