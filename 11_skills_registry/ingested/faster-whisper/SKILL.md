---
name: faster-whisper
description: Faster Whisper transcription with CTranslate2 faster-whisper** is a reimplementation of OpenAI's Whisper model using CTranslate2, which is a fast infe (Python, 
---
# SYSTRAN/faster-whisper

- Source: `https://github.com/SYSTRAN/faster-whisper.git`
- Local path: `13_vendor_reference/faster-whisper`
- Commit: `6195942` | License: `MIT`
- Stack: Python

## Capabilities Summary
Faster Whisper transcription with CTranslate2 faster-whisper** is a reimplementation of OpenAI's Whisper model using CTranslate2, which is a fast inference engine for Transformer models. This implementation is up to 4 times faster than openai/whisper for the same accuracy while using less memory. The efficiency can be further improved with 8-bit quantization on both CPU and GPU. For reference, here's the time and memory usage that are required to transcribe **13 minutes** of audio using different implementations: openai/whisper@v20240930 whisper.cpp@v1.7.2 transformers@v4.46.3 faster-whisper@v1.1.0 Large-v2 model on GPU Implementation | Precision | Beam size | Time | VRAM Usage openai/whisper | fp16 | 5 | 2m23s | 4708MB whisper.cpp (Flash Attention) | fp16 | 5 | 1m05s | 4127MB transformers (SDPA)[^1] | fp16 | 5 | 1m52s | 4960MB faster-whisper | fp16 | 5 | 1m03s | 4525MB faster-whisper (`

Quarantined reference pointer: retrieved lazily via FTS5 so 60+ repos consume <5 MB RAM; never hot-load untrusted code in-process.
