# AgentMemory MCP Sidecar (Disabled by Default)

- Upstream: `rohitg00/agentmemory` (Apache-2.0 wrapper; default `iii` engine runtime uses **Elastic License 2.0**).
- Status: **Disabled by default** in `01_core/sprite_core/config.toml` (`[tools.mcp.servers.agentmemory] enabled = false`).
- Why isolated: Personal/self-hosted use is allowed under Elastic-2.0, but offering it as a managed SaaS is restricted. Core SpriteAssistant memory runs on Apache-2.0 / MIT (`sprite_memory` SQLite + FTS5 + optional Mem0/Chroma).
- Opt-in launch: `npx -y @agentmemory/agentmemory` (API `:3111`, Viewer `:3113`), then set `enabled = true` in `config.toml`.
