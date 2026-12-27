---
name: personaplex-voice
description: Full-duplex speech-to-speech sidecar (opt-in GPU) with Ollama VRAM eviction guardrail
---
# PersonaPlex & CPU Voice Pipeline

Source: `13_vendor_reference/personaplex`.
Default voice stays CPU/browser-native; enabling GPU PersonaPlex calls `OllamaAdapter.unload()` (`keep_alive=0`) first.
