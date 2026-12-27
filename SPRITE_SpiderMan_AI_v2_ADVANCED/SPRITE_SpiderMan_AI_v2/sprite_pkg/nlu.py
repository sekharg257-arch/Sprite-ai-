"""NLU v2: wake-word strip, Hinglish synonyms, fuzzy app matching, reminder-time parsing. Pure stdlib."""
from __future__ import annotations
import re
from datetime import datetime, timedelta
from difflib import get_close_matches

# English + common Hinglish ways to say the same thing (our users speak Hinglish!)
SYNONYMS = {
    "open": ["open", "khol", "kholo", "khul", "launch", "start karo", "chalu karo"],
    "close": ["close", "band karo", "band kar", "bando"],
    "play": ["play", "bajao", "chalao", "sunao"],
    "search": ["search", "dhundo", "dhoondho", "google karo"],
    "screenshot": ["screenshot", "screen shot", "photo lo screen ka"],
    "volume up": ["volume up", "volume badhao", "awaz badhao", "tez karo"],
    "volume down": ["volume down", "volume kam karo", "awaz kam karo", "dhire karo"],
    "mute": ["mute", "awaz band karo"],
    "lock": ["lock", "band karo laptop"],
}
FLAT = {phrase: intent for intent, phrases in SYNONYMS.items() for phrase in phrases}

def strip_wake(text: str, wake_words) -> str:
    t = text.lower().strip()
    for w in sorted(wake_words, key=len, reverse=True):
        t = re.sub(rf"\b{re.escape(w.lower())}\b", " ", t)
    return re.sub(r"\s+", " ", t).strip(" ,.!?")

def normalize_synonyms(text: str) -> str:
    t = " " + text.lower() + " "
    for phrase in sorted(FLAT, key=len, reverse=True):
        t = t.replace(f" {phrase} ", f" {FLAT[phrase]} ")
    return t.strip()

def fuzzy_app(name: str, apps: dict) -> str | None:
    """'youtub', 'utube', 'notpad' -> the real app key. Handles speech-recognition mistakes."""
    name = name.lower().strip()
    if name in apps: return name
    hits = get_close_matches(name, list(apps.keys()), n=1, cutoff=0.55)
    return hits[0] if hits else None

def parse_reminder(text: str, now: datetime | None = None):
    """'remind me to call mom in 10 minutes' / '... at 7:30 pm' / '... tomorrow at 9 am'
    Returns (task, due_datetime) or (None, None)."""
    now = now or datetime.now()
    t = text.lower()
    m = re.search(r"(?:remind me|yaad dilao|reminder)\s+(?:to\s+)?(.+?)\s+(in|at|tomorrow)\b", t)
    if not m:
        m2 = re.search(r"(?:remind me|yaad dilao|reminder)\s+(?:to\s+)?(.+)", t)
        return (m2.group(1).strip(), now + timedelta(minutes=1)) if m2 else (None, None)
    task = m.group(1).strip()
    tail = t[m.end():]
    rel = re.search(r"(\d+)\s*(minute|min|hour|second|sec)s?\b", tail)
    if rel:
        n, unit = int(rel.group(1)), rel.group(2)
        delta = timedelta(minutes=n) if unit.startswith("min") else timedelta(hours=n) if unit.startswith("hour") else timedelta(seconds=n)
        return task, now + delta
    if "tomorrow" in t or m.group(2) == "tomorrow":
        base = now + timedelta(days=1)
        hm = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", tail)
        if hm: return task, _at(base, hm)
        return task, base.replace(hour=9, minute=0, second=0, microsecond=0)
    hm = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", tail)
    if hm:
        due = _at(now, hm)
        if due <= now: due += timedelta(days=1)
        return task, due
    return task, now + timedelta(minutes=1)

def _at(base: datetime, hm):
    h = int(hm.group(1)); mi = int(hm.group(2) or 0); ap = hm.group(3)
    if ap == "pm" and h < 12: h += 12
    if ap == "am" and h == 12: h = 0
    return base.replace(hour=h % 24, minute=mi, second=0, microsecond=0)

def extract_after(text: str, *triggers) -> str | None:
    for tr in triggers:
        idx = text.lower().find(tr)
        if idx >= 0:
            return text[idx + len(tr):].strip(" :for")
    return None
