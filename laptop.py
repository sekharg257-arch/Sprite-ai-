"""Read-only view of this laptop. Opens no file contents, changes nothing."""
import csv
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

from sprite_core.system_tools import get_system_telemetry, scan_installed_apps

SKIP = {"appdata", "node_modules", "__pycache__", "venv", "windows",
        "program files", "program files (x86)", "$recycle.bin"}


def files(root):
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in SKIP]
        for name in names:
            yield Path(folder) / name


def running():
    if os.name != "nt":
        return []
    out = subprocess.run(["tasklist", "/v", "/fo", "csv", "/nh"], capture_output=True,
                         text=True, errors="replace").stdout
    rows = csv.reader(out.splitlines())
    return sorted({r[0] for r in rows if len(r) > 8 and r[-1] not in ("N/A", "")})


def overview():
    print("SYSTEM\n" + json.dumps(get_system_telemetry(), indent=2, default=str))
    apps = scan_installed_apps(limit=1000)
    print(f"\nAPPS ({len(apps)})\n" + ", ".join(sorted(apps)))
    print("\nOPEN NOW\n" + ", ".join(running()))
    print("\nYOUR FOLDERS")
    for folder in sorted(p for p in Path.home().iterdir() if p.is_dir()):
        if folder.name.startswith(".") or folder.name.lower() in SKIP:
            continue
        kinds = Counter(f.suffix.lower() or "other" for f in files(folder))
        top = ", ".join(f"{k} {v}" for k, v in kinds.most_common(4))
        print(f"  {folder.name}: {sum(kinds.values())} files  {top}")


def find(word, root):
    found = 0
    for path in files(root):
        if word.lower() in path.name.lower():
            print(path)
            found += 1
            if found == 50:
                print("... first 50 shown. Use a more exact word.")
                return
    print(f"{found} found")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 2 and sys.argv[1] == "find":
        find(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else Path.home())
    else:
        overview()
