# License Manifest & Isolation Policy

Distribution assumption: **May share or host later** (strictest safe baseline).

| Source | License | Disposition | Isolation Boundary |
|---|---|---|---|
| `open-jarvis/OpenJarvis` | Apache-2.0 | Core Spine | Clean core dependency |
| `codeWithNitish01/OpenUltron` | Apache-2.0 | Core Adapt | Clean core dependency |
| `AbuZar-Ansarii/Ultron` | MIT | Selective Adapt | Orb state machine & DSP only; **unsafe hot-loader excluded** |
| `alimaandev/Friday` | MIT | Core Adapt | UI orb + doc RAG/KG |
| `OpenInterpreter/open-interpreter` | Apache-2.0 | Core Adapt | Rust Codex-fork ONLY (NOT legacy AGPL Python forks) |
| `mem0ai/mem0` | Apache-2.0 | Core Memory | Primary 3-tier memory pattern |
| `browser-use/browser-use` | MIT | Core Browser | CDP orchestration |
| `h4ckf0r0day/obscura` | Apache-2.0 | Core Browser Backend | External binary / Docker CDP sidecar |
| `lymvista/DeskDive` | MIT OR Apache-2.0 | Core Desktop | External stdio MCP binary |
| `walidboulanouar/freefall` | MIT | Pattern Adapt | Voice-to-click confirmation loop |
| `NVIDIA/NOCA` | Apache-2.0 | Optional Sandbox Worker | External WSL2/container profile |
| `NVIDIA/personaplex` | MIT code / NVIDIA Open Model / CC-BY-4.0 Moshi | Optional Voice Sidecar | External WSL2/Docker profile (`--profile voice-gpu`), attribution required |
| `NousResearch/hermes-agent` | MIT | Core Gateway Adapt | Channel adapter & pairing contract |
| `opencv-python-headless` (wheel) | Apache-2.0 (≥4.5.0) | Package Dependency | PyPI wheel; full `opencv/opencv` C++ repo NOT cloned |
| `K-Dense-AI/scientific-agent-skills` | MIT | Lazy Skill Pack | Markdown/data loaded via progressive disclosure |
| `mukul975/Anthropic-Cybersecurity-Skills` | Apache-2.0 | Lazy Skill Pack | Markdown/data loaded via progressive disclosure |
| `cathrynlavery/diagram-design` | MIT | Lazy Skill Pack | HTML/SVG editorial diagrams |
| `nextlevelbuilder/ui-ux-pro-max-skill` | MIT | Lazy Skill Pack + Tokens | Design tokens for `10_ui_hud` |
| `obra/superpowers` | MIT | Lazy Skill Pack (Dev) | Engineering workflows |
| `ai-boost/awesome-harness-engineering` | Verify on clone | Reference Only | Read-only in `13_vendor_reference/` |
| `Shubhamsaboo/awesome-llm-apps` | Apache-2.0 | Reference Only | Read-only in `13_vendor_reference/` |
| **`rohitg00/agentmemory`** | Apache-2.0 (iii runtime: **Elastic-2.0**) | **Optional Disabled Sidecar** | `05_memory_and_context/sidecars/agentmemory_mcp/` — disabled by default |
| **`volcengine/OpenViking`** | **AGPLv3** core (SDKs Apache-2.0) | **Disabled External Sidecar** | `05_memory_and_context/sidecars/openviking_agpl/` (`--profile agpl-openviking`); zero code imported into core |
| `react/react.gitspider` | N/A | **EXCLUDED** | Malformed URL; React 19 installed via npm inside `10_ui_hud` |
| `skydive-project/skydive` | Apache-2.0 | **EXCLUDED** | Archived Go/Gremlin network analyzer; unrelated to OpenAI Skydive |

Automated enforcement: `uv run python 15_ops_and_scripts/license_audit.py` fails on any AGPL/Elastic-2.0 direct dependency in `pyproject.toml` or `10_ui_hud/package.json`.
