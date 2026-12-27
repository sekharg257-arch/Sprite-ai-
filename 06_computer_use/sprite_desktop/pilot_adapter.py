from __future__ import annotations

import uuid
from typing import Any

from sprite_core.models import ApprovalToken, RiskTier, ToolProposal
from sprite_core.policy import redact_secrets, verify_approval
from sprite_desktop.port import (
    UNTRUSTED_SCREEN_TAG,
    DesktopAction,
    DesktopObservation,
    DesktopPort,
)


class DesktopPilotAdapter:
    """OpenUltron/freefall observe -> propose -> HITL verify -> act loop."""

    def __init__(self, desktop: DesktopPort, *, require_voiceprint_for_tier3: bool = True) -> None:
        self.desktop = desktop
        self.require_voiceprint_for_tier3 = require_voiceprint_for_tier3

    async def observe(self) -> DesktopObservation:
        obs = await self.desktop.desktop_observe()
        return DesktopObservation(
            window_title=redact_secrets(obs.window_title),
            elements=obs.elements,
            text_summary=redact_secrets(obs.text_summary),
            source_trust=UNTRUSTED_SCREEN_TAG,
        )

    def propose_action(
        self,
        action: DesktopAction,
        *,
        summary: str = "",
        risk_tier: RiskTier = RiskTier.MUTATION,
        proposal_id: str | None = None,
    ) -> ToolProposal:
        """Builds a HITL proposal always tainted as untrusted_screen (minimum Tier-2)."""
        enforced = max(int(risk_tier), int(RiskTier.MUTATION))
        return ToolProposal(
            proposal_id=proposal_id or f"desk-{uuid.uuid4().hex[:10]}",
            tool_name=f"desktop_act_{action.action_type}",
            server_id="deskdive",
            args={
                "action_type": action.action_type,
                "target": action.target,
                "text": action.text,
            },
            risk_tier=RiskTier(enforced),
            summary=summary or f"Desktop action '{action.action_type}'",
            source_trust=UNTRUSTED_SCREEN_TAG,
        )

    async def execute_action(
        self,
        action: DesktopAction,
        proposal: ToolProposal,
        token: ApprovalToken | None,
    ) -> dict[str, Any]:
        expected_args = {
            "action_type": action.action_type,
            "target": action.target,
            "text": action.text,
        }
        if proposal.args != expected_args:
            return {"ok": False, "status": "blocked", "reason": "action_args_mismatch"}
        allowed, reason = verify_approval(
            proposal,
            token,
            require_voiceprint_for_tier3=self.require_voiceprint_for_tier3,
        )
        if not allowed:
            return {"ok": False, "status": "blocked", "reason": reason, "proposal_id": proposal.proposal_id}
        res = await self.desktop.desktop_act(action)
        return {"ok": bool(res.get("ok")), "status": "executed", "result": res}
