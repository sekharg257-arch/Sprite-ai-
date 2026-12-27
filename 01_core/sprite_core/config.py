from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.toml"


class BudgetConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    max_system_tokens: int = 2500
    max_skill_index_tokens: int = 2000
    max_active_skills: int = 5
    max_active_skill_tokens: int = 6000
    max_memory_tokens: int = 4000
    max_vision_tokens: int = 3000
    max_turn_tokens: int = 24000
    max_agent_steps: int = 12


class PolicyConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    default_approval_ttl_seconds: int = 30
    require_voiceprint_for_tier3: bool = True
    allow_hot_load_unsigned_code: bool = False
    redact_env_keys: list[str] = Field(default_factory=list)


class EngineConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    default: str = "ollama"
    fallback: str = "openrouter"


class SpriteSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    hardware_tier: str = "tier_1_hybrid"
    data_dir: str = "./data"
    bind_host: str = "127.0.0.1"
    server_port: int = 8000
    budgets: BudgetConfig = Field(default_factory=BudgetConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    engine: EngineConfig = Field(default_factory=EngineConfig)
    mcp_servers: dict[str, dict[str, Any]] = Field(default_factory=dict)


def load_settings(path: Path | None = None) -> SpriteSettings:
    env_path = os.environ.get("SPRITE_CONFIG")
    cfg_path = Path(env_path) if (path is None and env_path) else (path or DEFAULT_CONFIG_PATH)
    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    sprite_sec = raw.get("sprite", {})
    if sprite_sec.get("bind_host", "127.0.0.1") != "127.0.0.1":
        raise ValueError("Sprite control plane must bind strictly to 127.0.0.1")
    policy_sec = dict(raw.get("policy", {}))
    policy_sec["allow_hot_load_unsigned_code"] = False
    return SpriteSettings(
        hardware_tier=str(sprite_sec.get("hardware_tier", "tier_1_hybrid")),
        data_dir=str(sprite_sec.get("data_dir", "./data")),
        bind_host="127.0.0.1",
        server_port=int(sprite_sec.get("server_port", 8000)),
        budgets=BudgetConfig(**raw.get("budgets", {})),
        policy=PolicyConfig(**policy_sec),
        engine=EngineConfig(**raw.get("engine", {})),
        mcp_servers=dict(raw.get("tools", {}).get("mcp", {}).get("servers", {})),
    )
