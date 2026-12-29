"""One question, searched everywhere: "find all resume", "find all college photos"."""
import asyncio
import os
import re
from pathlib import Path

from sprite_core import repo_brain
from sprite_core.system_tools import scan_installed_apps

ASK = re.compile(r"^(?:find all|search everything for|search my laptop for) (.+)$")
PICS = (".jpg", ".jpeg", ".png", ".webp", ".heic")
KINDS = {"photos": PICS, "images": PICS, "pictures": PICS,
         "videos": (".mp4", ".mkv", ".mov"), "pdfs": (".pdf",),
         "documents": (".pdf", ".docx", ".doc", ".txt", ".xlsx", ".pptx")}
SAFE = PICS + KINDS["videos"] + KINDS["documents"] + (".md", ".csv", ".mp3")
SKIP = {"appdata", "node_modules", "__pycache__", "venv"}


def scan(words, kinds):
    """Match every word against the path inside the user folder."""
    folders, files = [], []
    for root in ("",):
        for folder, dirs, names in os.walk(Path.home() / root):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in SKIP]
            inside = os.path.relpath(folder, Path.home()).lower()
            if not kinds:
                folders += [os.path.join(folder, d) for d in dirs if all(w in d.lower() for w in words)]
            for name in names:
                low = name.lower()
                full = inside + os.sep + low
                if low.endswith(kinds or SAFE) and all(w in full for w in words):
                    files.append(os.path.join(folder, name))
    files.sort(key=lambda f: os.stat(f).st_mtime, reverse=True)
    return folders, files


async def handle(brain, low):
    asked = ASK.match(low)
    if not asked:
        return None
    words, kinds = [], ()
    for word in asked.group(1).split():
        if word in KINDS:
            kinds += KINDS[word]
        elif word not in ("my", "the", "of"):
            words.append(word)
    folders, files = await asyncio.to_thread(scan, words, kinds)
    parts = []
    if words and not kinds:
        apps = [a for a in scan_installed_apps(limit=1000) if all(w in a for w in words)]
        if apps:
            parts.append("APPS (say: open NAME)\n" + "\n".join(apps[:8]))
    if folders:
        parts.append(f"FOLDERS ({len(folders)})\n" + "\n".join(folders[:8]))
    brain._found_files = files[:8]
    if files:
        listing = "\n".join(f"{i}. {f}" for i, f in enumerate(files[:8], 1))
        parts.append(f"FILES ({len(files)} found, newest first. Say: open 1)\n{listing}")
    if words and not kinds:
        code = await asyncio.to_thread(repo_brain.search, " ".join(words), 4)
        found = [line.strip("[]") for line in code.splitlines() if line.startswith("[")]
        if found:
            parts.append("IN YOUR REPOS\n" + "\n".join(found))
    return {"reply": "\n\n".join(parts) or "I found nothing for that.", "tool": "find_all"}

