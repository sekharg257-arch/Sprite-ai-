---
name: mnemebrain-lite
description: MnemeBrain Lite MnemeBrain Lite is the open-source belief-state engine for AI agents. Instead of storing text memories, it maintains a **belief graph* (Python, 
---
# mnemebrain/mnemebrain-lite

- Source: `https://github.com/mnemebrain/mnemebrain-lite.git`
- Local path: `13_vendor_reference/mnemebrain-lite`
- Commit: `b322e4c` | License: `MIT`
- Stack: Python, Docker

## Capabilities Summary
MnemeBrain Lite MnemeBrain Lite is the open-source belief-state engine for AI agents. Instead of storing text memories, it maintains a **belief graph** with evidence, provenance, and confidence. Beliefs use **Belnap four-valued truth states** (TRUE / FALSE / BOTH / NEITHER) and update via **evidence-driven revision**. Evidence is tracked with **SUPPORTS / ATTACKS polarity** and scored using **log-odds confidence**. Most agent memory systems cannot represent contradictions; MnemeBrain Lite treats contradiction as a first-class state. MnemeBrain is to agent beliefs what a database is to application state. ⭐ **Building AI agents?** Run the BMB benchmark on your memory stack. No API keys. No LLM calls. See how your system handles contradictions, belief revision, and temporal decay — in 60 seconds. Core Primitives Primitive | Class | Description Belief** | `Belief` | A claim the agent current

Quarantined reference pointer: retrieved lazily via FTS5 so 60+ repos consume <5 MB RAM; never hot-load untrusted code in-process.
