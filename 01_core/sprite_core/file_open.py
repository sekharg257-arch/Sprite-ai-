"""Open the owner's documents by name: "open my resume", then "open 2"."""
import asyncio
import os
import re

from sprite_core import laptop_search
from sprite_core.system_tools import scan_installed_apps

SAFE = (".pdf", ".docx", ".doc", ".txt", ".md", ".xlsx", ".pptx", ".csv",
        ".jpg", ".jpeg", ".png", ".mp4", ".mp3")
FOLDERS = {"documents", "downloads", "desktop", "pictures", "videos", "music"}


async def handle(brain, low):
    picked = re.match(r"^open (?:number )?([1-8])$", low)
    files = getattr(brain, "_found_files", [])
    if low in ("open all", "open all of them") and files:
        for name in files:
            os.startfile(name)  # noqa: S606 - path allowlisted by SAFE doc extensions
        return {"reply": f"Opening {len(files)} files.", "tool": "file_open"}
    if picked and files:
        number = int(picked.group(1))
        if number > len(files):
            return {"reply": f"Pick a number from 1 to {len(files)}.", "tool": "file_open"}
        os.startfile(files[number - 1])  # noqa: S606 - path allowlisted by SAFE doc extensions
        return {"reply": "Opening " + files[number - 1], "tool": "file_open"}
    asked = re.match(r"^open (?:my|file) (.+)$", low)
    if not asked:
        return None
    name = asked.group(1)
    if name in FOLDERS or name in scan_installed_apps(limit=1000):
        return None
    hits = await asyncio.to_thread(laptop_search.search, name, 200)
    hits = [h for h in hits if h.lower().endswith(SAFE)][:8]
    if not hits:
        return None
    brain._found_files = hits
    listing = "\n".join(f"{i}. {h}" for i, h in enumerate(hits, 1))
    return {"reply": listing + "\nSay: open 1 (or another number)", "tool": "file_open"}
