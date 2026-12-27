from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sprite_core.config import SpriteSettings
from sprite_core.events import EventBus
from sprite_core.mcp_bus import MCPBus
from sprite_core.models import ActivityTag, ApprovalToken, OrbState, ToolProposal
from sprite_core.policy import redact_secrets, verify_approval
from sprite_core.registry import SpriteRegistries


class SpriteRouter:
    """Single async orchestrator spine enforcing budgets, HITL gates, and kill-switch."""

    def __init__(
        self,
        settings: SpriteSettings,
        *,
        event_bus: EventBus | None = None,
        mcp_bus: MCPBus | None = None,
        registries: SpriteRegistries | None = None,
    ) -> None:
        self.settings = settings
        self.events = event_bus or EventBus()
        self.mcp = mcp_bus or MCPBus()
        self.registries = registries or SpriteRegistries()
        self.orb_state = OrbState.IDLE
        self._cancel_flag = asyncio.Event()
        self._pending_proposals: dict[str, ToolProposal] = {}
        self._kill_callbacks: list[Callable[[], Awaitable[None]]] = []

    def add_kill_callback(self, cb: Callable[[], Awaitable[None]]) -> None:
        self._kill_callbacks.append(cb)

    def reset_kill(self) -> None:
        self._cancel_flag.clear()

    async def _transition(
        self,
        state: OrbState,
        event_type: str = "state_changed",
        payload: dict[str, Any] | None = None,
        activity: ActivityTag = ActivityTag.NONE,
    ) -> None:
        self.orb_state = state
        await self.events.publish(event_type, state, payload or {}, activity=activity)

    async def kill(self, reason: str = "user_kill_switch") -> dict[str, Any]:
        self._cancel_flag.set()
        self._pending_proposals.clear()
        for cb in self._kill_callbacks:
            try:
                await cb()
            except Exception as exc:
                logging.getLogger(__name__).warning("kill callback failed: %s", redact_secrets(str(exc)))
        await self._transition(OrbState.IDLE, "kill_switch", {"reason": reason})
        return {"killed": True, "reason": reason, "orb_state": self.orb_state.value}

    async def chat(
        self,
        prompt: str,
        *,
        model_adapter: Any,
        system_prompt: str = "",
        activity: ActivityTag = ActivityTag.COGNITION,
    ) -> dict[str, Any]:
        if self._cancel_flag.is_set():
            return {"ok": False, "error": "cancelled_by_kill_switch", "reply": ""}
        await self._transition(OrbState.THINKING, "chat_started", {"chars": len(prompt)}, activity)
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        try:
            raw_reply = await model_adapter.generate(messages)
            reply = redact_secrets(str(raw_reply))
            await self._transition(OrbState.SPEAKING, "chat_reply", {"reply": reply[:240]}, activity)
            await self._transition(OrbState.IDLE, "turn_completed", {"chars": len(reply)})
            return {"ok": True, "reply": reply, "trace_id": uuid.uuid4().hex[:12]}
        except Exception as exc:
            msg = redact_secrets(str(exc))
            await self._transition(OrbState.IDLE, "chat_error", {"error": msg})
            return {"ok": False, "error": msg, "reply": ""}

    def stage_proposal(self, proposal: ToolProposal) -> ToolProposal:
        self._pending_proposals[proposal.proposal_id] = proposal
        return proposal

    async def execute_proposal(
        self,
        proposal: ToolProposal,
        token: ApprovalToken | None = None,
    ) -> dict[str, Any]:
        if self._cancel_flag.is_set():
            return {"ok": False, "status": "cancelled_by_kill_switch"}
        allowed, reason = verify_approval(
            proposal,
            token,
            require_voiceprint_for_tier3=self.settings.policy.require_voiceprint_for_tier3,
        )
        if not allowed:
            self.stage_proposal(proposal)
            await self._transition(
                OrbState.IDLE,
                "approval_required",
                {
                    "proposal_id": proposal.proposal_id,
                    "tool_name": proposal.tool_name,
                    "risk_tier": int(proposal.risk_tier),
                    "source_trust": proposal.source_trust,
                    "reason": reason,
                },
            )
            return {"ok": False, "status": "blocked", "reason": reason, "proposal_id": proposal.proposal_id}

        self._pending_proposals.pop(proposal.proposal_id, None)
        await self._transition(
            OrbState.EXECUTING,
            "tool_executing",
            {"proposal_id": proposal.proposal_id, "tool_name": proposal.tool_name},
        )
        try:
            result = await self.mcp.invoke(proposal)
            safe_result = redact_secrets(str(result))
            await self._transition(OrbState.IDLE, "tool_completed", {"proposal_id": proposal.proposal_id})
            return {"ok": True, "status": "executed", "result": safe_result}
        except Exception as exc:
            err = redact_secrets(str(exc))
            await self._transition(OrbState.IDLE, "tool_failed", {"proposal_id": proposal.proposal_id, "error": err})
            return {"ok": False, "status": "error", "error": err}

    def pending_proposals(self) -> list[ToolProposal]:
        return list(self._pending_proposals.values())
