---
name: openedai-speech
description: OpenedAI Speech Notice - This software is mostly obsolete and will no longer be updated. Some Alternatives - An OpenAI API compatible text to speech ser (Python
---
# matatonic/openedai-speech

- Source: `https://github.com/matatonic/openedai-speech.git`
- Local path: `13_vendor_reference/openedai-speech`
- Commit: `31f0335` | License: `                    gnu affero general public license` (isolated reference/sidecar — copyleft/custom license)
- Stack: Python, Docker

## Capabilities Summary
OpenedAI Speech Notice: This software is mostly obsolete and will no longer be updated. Some Alternatives: An OpenAI API compatible text to speech server. Compatible with the OpenAI audio/speech API Serves the /v1/audio/speech endpoint Not affiliated with OpenAI in any way, does not require an OpenAI API Key A free, private, text-to-speech server with custom voice cloning Full Compatibility: `tts-1`: `alloy`, `echo`, `fable`, `onyx`, `nova`, and `shimmer` (configurable) `tts-1-hd`: `alloy`, `echo`, `fable`, `onyx`, `nova`, and `shimmer` (configurable, uses OpenAI samples by default) response_format: `mp3`, `opus`, `aac`, `flac`, `wav` and `pcm` speed 0.25-4.0 (and more) Model `tts-1` via piper tts (very fast, runs on cpu) You can map your own piper voices via the `voice_to_speaker.yaml` configuration file Model `tts-1-hd` via coqui-ai/TTS xtts_v2 voice cloning (fast, but requires around 

Quarantined reference pointer: retrieved lazily via FTS5 so 60+ repos consume <5 MB RAM; never hot-load untrusted code in-process.
