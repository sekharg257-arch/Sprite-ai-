"""Find the owner's files by name. Read-only."""
import os
import re
from pathlib import Path

ASK = re.compile(r"^(?:where(?: is|'s)? my|find my file|find file|find my) (.+)$")
SKIP = {"appdata", "node_modules", "__pycache__", "venv"}


def search(words, limit=8):
    wanted = words.lower().replace(" file", "").split()
    hits, seen = [], set()
    for root in ("OneDrive", "Documents", "Desktop", "Downloads"):
        for folder, dirs, names in os.walk(Path.home() / root):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in SKIP]
            for name in names:
                path = os.path.join(folder, name)
                if path not in seen and all(w in name.lower() for w in wanted):
                    seen.add(path)
                    hits.append(path)
                    if len(hits) == limit:
                        return hits
    return hits
