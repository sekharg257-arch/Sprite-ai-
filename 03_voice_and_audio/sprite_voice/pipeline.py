from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import Any

from sprite_voice.dsp_filter import apply_dsp_filter
from sprite_voice.speaker_id import SpeakerVerifier


@dataclass(frozen=True)
class VoiceConfig:
    """CPU-pinned voice pipeline configuration preserving 6 GB RTX 3050 VRAM for Ollama."""

    wake_words: tuple[str, ...] = ("sprite", "spidey")
    sample_rate_hz: int = 16000
    stt_model: str = "base.en"
    stt_device: str = "cpu"
    stt_compute_type: str = "int8"
    tts_voice: str = "en_US-amy-medium"
    dsp_enabled: bool = False
    voiceprint_threshold: float = 0.82


class VoicePipeline:
    """Coordinates optional wake/VAD/STT/TTS backends plus offline voiceprint gate."""

    def __init__(self, config: VoiceConfig | None = None, verifier: SpeakerVerifier | None = None) -> None:
        self.config = config or VoiceConfig()
        self.verifier = verifier or SpeakerVerifier(threshold=self.config.voiceprint_threshold)

    def backend_availability(self) -> dict[str, bool]:
        return {
            "faster_whisper": importlib.util.find_spec("faster_whisper") is not None,
            "openwakeword": importlib.util.find_spec("openwakeword") is not None,
            "sounddevice": importlib.util.find_spec("sounddevice") is not None,
            "scipy": importlib.util.find_spec("scipy") is not None,
        }

    def status(self) -> dict[str, Any]:
        return {
            "device": self.config.stt_device,
            "compute_type": self.config.stt_compute_type,
            "wake_words": list(self.config.wake_words),
            "tts_voice": self.config.tts_voice,
            "dsp_enabled": self.config.dsp_enabled,
            "backends": self.backend_availability(),
            "personaplex_sidecar": "opt-in profile 'voice-gpu' (requires OllamaAdapter.unload())",
        }

    def detect_wake_word(self, transcript: str) -> str | None:
        low = transcript.lower()
        for word in self.config.wake_words:
            if word.lower() in low:
                return word
        return None

    def postprocess_audio(self, samples: list[float]) -> list[float]:
        filtered = apply_dsp_filter(samples, enabled=self.config.dsp_enabled)
        return [float(x) for x in filtered]

    def verify_tier3_speaker(self, speaker_id: str, embedding: list[float]) -> tuple[bool, float]:
        return self.verifier.verify(speaker_id, embedding)
