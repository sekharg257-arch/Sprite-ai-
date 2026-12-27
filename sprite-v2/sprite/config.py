from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

SPRITE_HOME = Path(os.environ.get("SPRITE_HOME", Path.home() / ".sprite"))
CONFIG_PATH = SPRITE_HOME / "config.toml"
OPENJARVIS_HOME = Path(os.environ.get("OPENJARVIS_HOME", Path.home() / ".openjarvis"))
ULTRON_MEMORY_DB = OPENJARVIS_HOME / "memory.db"

_FIELDS = ("host", "port", "model", "timeout", "redact",
           "open_browser", "ultron_cmd", "repo")


@dataclass
class SpriteConfig:
    host: str = "127.0.0.1"
    port: int = 8000
    model: str = ""
    timeout: float = 120.0
    redact: bool = True
    open_browser: bool = True
    ultron_cmd: str = ""
    repo: str = ""

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"


def _coerce(existing, value):
    if isinstance(existing, bool):
        return bool(value)
    if isinstance(existing, int):
        try:
            return int(value)
        except (TypeError, ValueError):
            return existing
    if isinstance(existing, float):
        try:
            return float(value)
        except (TypeError, ValueError):
            return existing
    return str(value)


def load_config(path: Path | None = None) -> SpriteConfig:
    cfg = SpriteConfig()
    p = path or CONFIG_PATH
    if p.exists():
        try:
            with p.open("rb") as fh:
                data = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError):
            data = {}
        section = data.get("sprite", data) if isinstance(data, dict) else {}
        for key in _FIELDS:
            if key in section:
                setattr(cfg, key, _coerce(getattr(cfg, key), section[key]))

    if os.environ.get("SPRITE_HOST"):
        cfg.host = os.environ["SPRITE_HOST"]
    if os.environ.get("SPRITE_PORT"):
        try:
            cfg.port = int(os.environ["SPRITE_PORT"])
        except ValueError:
            pass
    if os.environ.get("SPRITE_MODEL"):
        cfg.model = os.environ["SPRITE_MODEL"]
    if os.environ.get("SPRITE_ULTRON_REPO"):
        cfg.repo = os.environ["SPRITE_ULTRON_REPO"]
    return cfg
