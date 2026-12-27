"""Plugin system: drop a .py file in plugins/ exposing
   COMMANDS = [(compiled_regex, handler(brain, match, text) -> str)]
and SPRITE auto-loads it (if config.plugins_enabled). Bad plugins are skipped, never crash SPRITE."""
from __future__ import annotations
import importlib.util
from pathlib import Path
from .logger import get_logger
log = get_logger("plugins")

BASE = Path(__file__).resolve().parent.parent

def load_plugins(enabled: bool):
    commands, loaded = [], []
    if not enabled: return commands, loaded
    folder = BASE / "plugins"
    if not folder.exists(): return commands, loaded
    for f in sorted(folder.glob("*.py")):
        if f.name.startswith("_"): continue
        try:
            spec = importlib.util.spec_from_file_location(f"plugin_{f.stem}", f)
            mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
            for pat, fn in getattr(mod, "COMMANDS", []):
                commands.append((pat, fn))
            loaded.append(f.stem)
        except Exception as e:
            log.warning("plugin %s failed to load: %s", f.stem, e)
    return commands, loaded
