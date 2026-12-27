---
name: personaplex
description: PersonaPlex - Voice and Role Control for Full Duplex Conversational Speech Models PersonaPlex is a real-time, full-duplex speech-to-speech conversation (Docker,
---
# NVIDIA/personaplex

- Source: `https://github.com/NVIDIA/personaplex.git`
- Local path: `13_vendor_reference/personaplex`
- Commit: `5eaf657` | License: `unknown`
- Stack: Docker

## Capabilities Summary
PersonaPlex: Voice and Role Control for Full Duplex Conversational Speech Models PersonaPlex is a real-time, full-duplex speech-to-speech conversational model that enables persona control through text-based role prompts and audio-based voice conditioning. Trained on a combination of synthetic and real conversations, it produces natural, low-latency spoken interactions with a consistent persona. PersonaPlex is based on the Moshi architecture and weights. NEW:** the system prompt (voice + text) now stays in the model's context for the whole conversation instead of dropping out of context. The prompt also acts as the attention sink. This enabled endless stable conversations while preserving voice and role. However, conversation memory is still limited to a sliding window of the last ~2.5 minutes ((2048-system_prompt_frames)/12.5). Also the system prompt is loaded in one prefill instead of s

Quarantined reference pointer: retrieved lazily via FTS5 so 60+ repos consume <5 MB RAM; never hot-load untrusted code in-process.
