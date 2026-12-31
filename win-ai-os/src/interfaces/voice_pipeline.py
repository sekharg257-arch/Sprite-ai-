"""Full-duplex voice pipeline with barge-in interruption, kill-epoch abort, and redaction."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from common.vault import SecretScrubber


class VoiceState(StrEnum):
    """Finite state machine states for the full-duplex voice pipeline."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"


class VadPort(Protocol):
    """Voice activity detector interface evaluating raw audio frames."""

    def is_speech(self, frame: bytes) -> bool:
        """Return True if frame contains active human speech."""


class AsrPort(Protocol):
    """Automatic speech recognition interface converting audio buffer to text."""

    def transcribe(self, audio_buffer: bytes) -> str:
        """Return transcript text decoded from accumulated speech audio bytes."""


class TtsPort(Protocol):
    """Text-to-speech interface supporting streaming synthesis and instant cancel."""

    @property
    def is_speaking(self) -> bool:
        """Return True while a TTS audio stream is currently active."""

    def synthesize(self, text: str) -> list[bytes]:
        """Synthesize scrubbed reply text into playable audio chunks."""

    def cancel(self) -> None:
        """Immediately halt the active TTS output stream."""


class VoiceEvent(BaseModel):
    """Immutable event emitted after processing one audio frame."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: VoiceState
    transcript: str | None = None
    response_text: str | None = None
    tts_chunk: bytes | None = None
    interrupted: bool = False
    halted_by_kill: bool = False
    reason: str = ""


class MockVad:
    """Deterministic VAD mock driven by an explicit pattern or frame byte marker."""

    def __init__(
        self,
        speech_pattern: Sequence[bool] | None = None,
        *,
        speech_prefix: bytes = b"SPEECH",
    ) -> None:
        self._pattern = list(speech_pattern) if speech_pattern is not None else None
        self._cursor = 0
        self._prefix = speech_prefix

    def is_speech(self, frame: bytes) -> bool:
        """Return scripted decision or True when frame carries speech_prefix."""
        if self._pattern is not None and self._cursor < len(self._pattern):
            decision = self._pattern[self._cursor]
            self._cursor += 1
            return decision
        return frame.startswith(self._prefix)


class MockAsr:
    """Deterministic ASR mock returning queued transcripts or UTF-8 frame text."""

    def __init__(self, transcripts: Sequence[str] | None = None) -> None:
        self._queue = list(transcripts) if transcripts is not None else []
        self.calls = 0

    def transcribe(self, audio_buffer: bytes) -> str:
        """Pop the next scripted transcript or decode audio_buffer safely."""
        self.calls += 1
        if self._queue:
            return self._queue.pop(0)
        raw = audio_buffer.replace(b"SPEECH:", b"").replace(b"SPEECH", b"")
        return raw.decode("utf-8", errors="ignore").strip()


class MockTts:
    """Deterministic TTS mock tracking active playback and barge-in cancellations."""

    def __init__(self, chunk_size: int = 12) -> None:
        if chunk_size < 1:
            raise ValueError("chunk_size must be >= 1")
        self._chunk_size = chunk_size
        self._speaking = False
        self.cancelled_count = 0
        self.spoken_texts: list[str] = []

    @property
    def is_speaking(self) -> bool:
        """Return True when simulated TTS output stream is active."""
        return self._speaking

    def synthesize(self, text: str) -> list[bytes]:
        """Split encoded text into deterministic chunks and mark stream active."""
        encoded = text.encode("utf-8")
        if not encoded:
            self._speaking = False
            return []
        self._speaking = True
        self.spoken_texts.append(text)
        return [
            encoded[idx : idx + self._chunk_size]
            for idx in range(0, len(encoded), self._chunk_size)
        ]

    def cancel(self) -> None:
        """Immediately stop active playback and increment cancellation counter."""
        if self._speaking:
            self._speaking = False
            self.cancelled_count += 1

    def finish(self) -> None:
        """Mark playback complete once all synthesized chunks are emitted."""
        self._speaking = False


class FullDuplexVoicePipeline:
    """Full-duplex VAD/ASR/TTS state machine with barge-in, kill-epoch, and scrubbing."""

    def __init__(
        self,
        vad: VadPort,
        asr: AsrPort,
        tts: TtsPort,
        *,
        scrubber: SecretScrubber | None = None,
        kill_epoch_provider: Callable[[], int] | None = None,
        respond_callback: Callable[[str], str] | None = None,
        end_silence_frames: int = 2,
    ) -> None:
        if end_silence_frames < 1:
            raise ValueError("end_silence_frames must be >= 1")
        self._vad = vad
        self._asr = asr
        self._tts = tts
        self._scrubber = scrubber if scrubber is not None else SecretScrubber()
        self._kill_epoch_provider = kill_epoch_provider or (lambda: 0)
        self._respond_cb = respond_callback or (lambda prompt: f"Ack: {prompt}")
        self._end_silence_frames = end_silence_frames

        self._start_epoch = self._current_epoch()
        self._state = VoiceState.IDLE
        self._state_history: list[VoiceState] = [VoiceState.IDLE]
        self._audio_buffer = bytearray()
        self._silence_streak = 0
        self._tts_queue: list[bytes] = []
        self.last_transcript: str | None = None

    @property
    def state(self) -> VoiceState:
        """Current voice pipeline FSM state."""
        return self._state

    @property
    def state_history(self) -> tuple[VoiceState, ...]:
        """Chronological sequence of FSM transitions observed."""
        return tuple(self._state_history)

    def _current_epoch(self) -> int:
        return self._kill_epoch_provider()

    def _transition(self, target: VoiceState) -> None:
        if self._state is not target:
            self._state = target
            self._state_history.append(target)

    def _abort_on_kill(self) -> VoiceEvent | None:
        if self._current_epoch() == self._start_epoch:
            return None
        self._tts.cancel()
        self._audio_buffer.clear()
        self._tts_queue.clear()
        self._silence_streak = 0
        self._transition(VoiceState.IDLE)
        return VoiceEvent(
            state=VoiceState.IDLE,
            halted_by_kill=True,
            reason="kill_epoch_bumped",
        )

    def reset_epoch(self) -> None:
        """Re-baseline kill_epoch after explicit owner resume."""
        self._start_epoch = self._current_epoch()
        self._audio_buffer.clear()
        self._tts_queue.clear()
        self._silence_streak = 0
        self._transition(VoiceState.IDLE)

    def _handle_barge_in(self, frame: bytes) -> VoiceEvent:
        self._tts.cancel()
        self._tts_queue.clear()
        self._audio_buffer.clear()
        self._audio_buffer.extend(frame)
        self._silence_streak = 0
        self._transition(VoiceState.INTERRUPTED)
        self._transition(VoiceState.LISTENING)
        return VoiceEvent(
            state=VoiceState.LISTENING,
            interrupted=True,
            reason="barge_in_interrupted_tts",
        )

    def _finalize_utterance(self) -> VoiceEvent:
        self._transition(VoiceState.THINKING)
        raw_audio = bytes(self._audio_buffer)
        self._audio_buffer.clear()
        self._silence_streak = 0

        killed = self._abort_on_kill()
        if killed is not None:
            return killed

        transcript = self._scrubber.scrub(self._asr.transcribe(raw_audio).strip())
        self.last_transcript = transcript
        if not transcript:
            self._transition(VoiceState.IDLE)
            return VoiceEvent(state=VoiceState.IDLE, transcript="", reason="empty_transcript")

        response_text = self._scrubber.scrub(self._respond_cb(transcript))
        killed = self._abort_on_kill()
        if killed is not None:
            return killed

        self._tts_queue = list(self._tts.synthesize(response_text))
        if not self._tts_queue:
            self._transition(VoiceState.IDLE)
            return VoiceEvent(
                state=VoiceState.IDLE,
                transcript=transcript,
                response_text=response_text,
                reason="no_tts_audio",
            )
        self._transition(VoiceState.SPEAKING)
        first_chunk = self._tts_queue.pop(0)
        return VoiceEvent(
            state=VoiceState.SPEAKING,
            transcript=transcript,
            response_text=response_text,
            tts_chunk=first_chunk,
            reason="speaking",
        )

    def _emit_next_tts_chunk(self) -> VoiceEvent:
        if self._tts_queue:
            chunk = self._tts_queue.pop(0)
            return VoiceEvent(state=VoiceState.SPEAKING, tts_chunk=chunk, reason="speaking")
        finish_fn = getattr(self._tts, "finish", None)
        if callable(finish_fn):
            finish_fn()
        self._transition(VoiceState.IDLE)
        return VoiceEvent(state=VoiceState.IDLE, reason="playback_complete")

    def process_frame(self, frame: bytes) -> VoiceEvent:
        """Advance the full-duplex FSM by one audio frame with kill-epoch checks."""
        killed = self._abort_on_kill()
        if killed is not None:
            return killed

        has_speech = self._vad.is_speech(frame)
        if self._state is VoiceState.SPEAKING:
            if has_speech:
                return self._handle_barge_in(frame)
            return self._emit_next_tts_chunk()

        if self._state is VoiceState.IDLE:
            if has_speech:
                self._audio_buffer.extend(frame)
                self._silence_streak = 0
                self._transition(VoiceState.LISTENING)
                return VoiceEvent(state=VoiceState.LISTENING, reason="speech_started")
            return VoiceEvent(state=VoiceState.IDLE, reason="silence")

        if has_speech:
            self._audio_buffer.extend(frame)
            self._silence_streak = 0
            return VoiceEvent(state=VoiceState.LISTENING, reason="speech_continuing")

        self._audio_buffer.extend(frame)
        self._silence_streak += 1
        if self._silence_streak >= self._end_silence_frames:
            return self._finalize_utterance()
        return VoiceEvent(state=VoiceState.LISTENING, reason="trailing_silence")
