from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from enum import IntEnum, StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OrbState(StrEnum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    SPEAKING = "SPEAKING"
    EXECUTING = "EXECUTING"


class ActivityTag(StrEnum):
    """Maps Ultron secondary HUD modes without bloating the 5-state core machine."""

    NONE = "NONE"
    CODE = "CODE"
    SEARCH = "SEARCH"
    SENTRY = "SENTRY"
    SONIC = "SONIC"
    COGNITION = "COGNITION"


class RiskTier(IntEnum):
    READ_ONLY = 0
    SCOPED_WRITE = 1
    MUTATION = 2
    DESTRUCTIVE = 3


class ToolProposal(BaseModel):
    model_config = ConfigDict(frozen=True)

    proposal_id: str
    tool_name: str
    server_id: str
    args: dict[str, Any]
    risk_tier: RiskTier
    summary: str
    source_trust: str = "user"

    def args_sha256(self) -> str:
        canonical = json.dumps(self.args, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ApprovalToken(BaseModel):
    model_config = ConfigDict(frozen=True)

    proposal_id: str
    args_sha256: str
    approver_channel: str
    voiceprint_verified: bool = False
    expires_at: datetime


class SpriteEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    event_id: str
    event_type: str
    orb_state: OrbState
    activity: ActivityTag = ActivityTag.NONE
    payload: dict[str, Any] = Field(default_factory=dict)
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
