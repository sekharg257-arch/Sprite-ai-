from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sprite_core.models import ApprovalToken, RiskTier, ToolProposal

SECRET_PATTERNS = (
    re.compile(r"(sk-[A-Za-z0-9_-]{20,})"),
    re.compile(r"(nvapi-[A-Za-z0-9_-]{20,})"),
    re.compile(r"(ghp_[A-Za-z0-9]{20,})"),
    re.compile(r"\b(cf[a-z]?t_[A-Za-z0-9_-]{20,})"),
    re.compile(r"(Bearer\s+[A-Za-z0-9._-]{20,})", re.IGNORECASE),
)

DESTRUCTIVE_TOOL_PATTERNS = (
    re.compile(
        r"(delete|remove|rm\s+-rf|rmdir|format|shutdown|reboot|send_email|payment|credential)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(del\s+/[fsq]|\berase\b|rd\s+/[sq]|remove-item\b.*-recurse|\bclear-content\b"
        r"|\bformat-volume\b|format\s+[a-z]:|\bdiskpart\b|reg\s+delete\b|cipher\s+/w"
        r"|\bbcdedit\b|git\s+clean\s+-fd|git\s+reset\s+--hard|drop\s+table\b"
        r"|truncate\s+table\b|\bwipe\b|\bshred\b)",
        re.IGNORECASE,
    ),
)

MUTATING_TOOL_PATTERNS = (
    re.compile(r"(shell|exec|click|type|write_file|submit|post|send_message)", re.IGNORECASE),
)

_MAX_ARG_SCAN_DEPTH = 8


def _iter_arg_strings(value: Any, *, depth: int = 0) -> list[str]:
    """Recursively collect string representations from proposal args without raising."""
    if depth > _MAX_ARG_SCAN_DEPTH or value is None or isinstance(value, bool | int | float):
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, bytes):
        return [value.decode("utf-8", errors="replace")]
    if isinstance(value, dict):
        out: list[str] = []
        for k, v in value.items():
            out.extend(_iter_arg_strings(k, depth=depth + 1))
            out.extend(_iter_arg_strings(v, depth=depth + 1))
        return out
    if isinstance(value, list | tuple | set | frozenset):
        items: list[str] = []
        for item in value:
            items.extend(_iter_arg_strings(item, depth=depth + 1))
        return items
    try:
        return [str(value)]
    except Exception:
        return []


def redact_secrets(text: str) -> str:
    cleaned = text
    for pattern in SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned


def redact_mapping(data: Any) -> Any:
    if isinstance(data, str):
        return redact_secrets(data)
    if isinstance(data, dict):
        return {k: redact_mapping(v) for k, v in data.items()}
    if isinstance(data, list):
        return [redact_mapping(v) for v in data]
    return data


def effective_risk_tier(proposal: ToolProposal) -> RiskTier:
    """Escalate risk when destructive/mutating or triggered from untrusted external context."""
    parts = [proposal.tool_name, proposal.summary, *_iter_arg_strings(proposal.args)]
    combined = " ".join(parts)
    tier = int(proposal.risk_tier)
    if any(p.search(combined) for p in DESTRUCTIVE_TOOL_PATTERNS):
        tier = max(tier, int(RiskTier.DESTRUCTIVE))
    elif any(p.search(proposal.tool_name) for p in MUTATING_TOOL_PATTERNS):
        tier = max(tier, int(RiskTier.MUTATION))
    if proposal.source_trust.startswith("untrusted_") and tier == int(RiskTier.SCOPED_WRITE):
        tier = int(RiskTier.MUTATION)
    return RiskTier(tier)


def verify_approval(
    proposal: ToolProposal,
    token: ApprovalToken | None,
    *,
    require_voiceprint_for_tier3: bool = True,
) -> tuple[bool, str]:
    tier = effective_risk_tier(proposal)
    if tier <= RiskTier.SCOPED_WRITE:
        return True, "auto_allowed"
    if token is None:
        return False, f"hitl_required_tier_{int(tier)}"
    if token.proposal_id != proposal.proposal_id:
        return False, "proposal_id_mismatch"
    if token.args_sha256 != proposal.args_sha256():
        return False, "args_hash_mismatch"
    now = datetime.now(UTC)
    expires = token.expires_at if token.expires_at.tzinfo else token.expires_at.replace(tzinfo=UTC)
    if now > expires:
        return False, "approval_expired"
    if tier == RiskTier.DESTRUCTIVE and require_voiceprint_for_tier3:
        if token.approver_channel == "voice" and not token.voiceprint_verified:
            return False, "voiceprint_required_for_tier3"
    return True, "approved"
