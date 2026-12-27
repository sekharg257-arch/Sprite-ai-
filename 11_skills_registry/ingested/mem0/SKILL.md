---
name: mem0
description: 📄 Benchmarking Mem0's token-efficient memory algorithm → New Memory Algorithm (April 2026) Benchmark | Old | New | Tokens | Latency p50 LoCoMo** | 71. (Python, 
---
# mem0ai/mem0

- Source: `https://github.com/mem0ai/mem0.git`
- Local path: `13_vendor_reference/mem0`
- Commit: `01e7109` | License: `Apache-2.0`
- Stack: Python

## Capabilities Summary
📄 Benchmarking Mem0's token-efficient memory algorithm → New Memory Algorithm (April 2026) Benchmark | Old | New | Tokens | Latency p50 LoCoMo** | 71.4 | **92.5** | 7.0K | 0.88s LongMemEval** | 67.8 | **94.4** | 6.8K | 1.09s BEAM (1M)** | — | **64.1** | 6.7K | 1.00s BEAM (10M)** | — | **48.6** | 6.9K | 1.05s All benchmarks run on the same production-representative model stack. Single-pass retrieval (one call, no agentic loops) at a top_200 retrieval budget. Scores reflect Mem0's managed platform, which includes proprietary optimizations not available in the open-source SDK; open-source users should expect directionally similar gains but not identical numbers. What changed: Single-pass ADD-only extraction** -- one LLM call, no UPDATE/DELETE. Memories accumulate; nothing is overwritten. Agent-generated facts are first-class** -- when an agent confirms an action, that information is now sto

Quarantined reference pointer: retrieved lazily via FTS5 so 60+ repos consume <5 MB RAM; never hot-load untrusted code in-process.
