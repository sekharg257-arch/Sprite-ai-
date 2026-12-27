from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sprite_core.models import RiskTier, ToolProposal
from sprite_core.policy import effective_risk_tier


@dataclass(frozen=True)
class MCPToolSpec:
    server_id: str
    tool_name: str
    description: str
    input_schema: dict[str, Any]
    declared_risk: RiskTier
    timeout_seconds: float = 30.0
    handler: Callable[[dict[str, Any]], Awaitable[Any]] | None = None


class MCPBus:
    """Central MCP tool registry enforcing server-side RiskTier floor & timeouts."""

    def __init__(self) -> None:
        self._tools: dict[str, MCPToolSpec] = {}
        self._servers: dict[str, dict[str, Any]] = {}

    def register_server(self, server_id: str, config: dict[str, Any]) -> None:
        self._servers[server_id] = dict(config)

    def register_tool(self, spec: MCPToolSpec) -> None:
        key = f"{spec.server_id}:{spec.tool_name}"
        self._tools[key] = spec

    def list_tools(self) -> list[MCPToolSpec]:
        return [self._tools[k] for k in sorted(self._tools)]

    def get_tool(self, server_id: str, tool_name: str) -> MCPToolSpec:
        key = f"{server_id}:{tool_name}"
        if key not in self._tools:
            raise KeyError(f"MCP tool '{key}' not registered")
        return self._tools[key]

    def build_proposal(
        self,
        proposal_id: str,
        server_id: str,
        tool_name: str,
        args: dict[str, Any],
        *,
        summary: str = "",
        source_trust: str = "user",
    ) -> ToolProposal:
        spec = self.get_tool(server_id, tool_name)
        raw = ToolProposal(
            proposal_id=proposal_id,
            tool_name=tool_name,
            server_id=server_id,
            args=args,
            risk_tier=spec.declared_risk,
            summary=summary or spec.description,
            source_trust=source_trust,
        )
        enforced = effective_risk_tier(raw)
        return raw.model_copy(update={"risk_tier": enforced})

    async def invoke(self, proposal: ToolProposal) -> Any:
        spec = self.get_tool(proposal.server_id, proposal.tool_name)
        if spec.handler is None:
            raise RuntimeError(f"MCP tool '{proposal.server_id}:{proposal.tool_name}' has no live handler")
        return await asyncio.wait_for(spec.handler(proposal.args), timeout=spec.timeout_seconds)
