"""Voice layer: TTS (pyttsx3, offline) + STT providers (Google free / faster-whisper local-offline).
Every provider degrades gracefully — SPRITE text mode works with zero voice libraries installed."""
from __future__ import annotations
import threading
from .logger import get_logger
log = get_logger("voice")

class TTS:
    def __init__(self, cfg):
        self.cfg = cfg; self._engine = None; self._lock = threading.Lock()
        self.on_state = None  # callback("speaking"|"idle") for the GUI orb

    def _set_state(self, s):
        if self.on_state:
            try: self.on_state(s)
            except Exception: pass

    def speak(self, text, also_print=True):
        if also_print: print(f"SPRITE: {text}")
        if not self.cfg.tts_enabled: return
        self._set_state("speaking")
        try:
            with self._lock:
                if self._engine is None:
                    import pyttsx3
                    self._engine = pyttsx3.init()
                    self._engine.setProperty("rate", int(self.cfg.voice_rate))
                    wanted = (self.cfg.voice_id_contains or "").lower()
                    if wanted:
                        for v in self._engine.getProperty("voices"):
                            if wanted in v.id.lower() or wanted in v.name.lower():
                                self._engine.setProperty("voice", v.id); break
                self._engine.say(text); self._engine.runAndWait()
        except Exception as e:
            log.debug("TTS failed (%s), falling back to text only", e)
        finally:
            self._set_state("idle")

class STT:
    def __init__(self, cfg):
        self.cfg = cfg; self.available = self._mic_available()
        self.on_state = None

    def _mic_available(self):
        try:
            import speech_recognition  # noqa
            return True
        except Exception:
            return False

    def _set_state(self, s):
        if self.on_state:
            try: self.on_state(s)
            except Exception: pass

    def listen(self, timeout=6, phrase_time=8) -> str:
        """Recognised lowercase text, or '' on any failure. Provider: cfg.stt_provider."""
        if self.cfg.stt_provider == "whisper":
            return self._listen_whisper(timeout, phrase_time)
        try:
            import speech_recognition as sr
            self._set_state("listening")
            r = sr.Recognizer(); r.pause_threshold = 0.8
            with sr.Microphone() as mic:
                r.adjust_for_ambient_noise(mic, duration=0.6)
                audio = r.listen(mic, timeout=timeout, phrase_time_limit=phrase_time)
            return r.recognize_google(audio).lower()
        except Exception as e:
            log.debug("STT google failed: %s", e); return ""
        finally:
            self._set_state("idle")

    def _listen_whisper(self, timeout, phrase_time):
        """Fully-local STT via faster-whisper (optional install). Falls back to Google on any error."""
        try:
            import speech_recognition as sr
            from faster_whisper import WhisperModel  # type: ignore
            self._set_state("listening")
            if not hasattr(self, "_model"):
                self._model = WhisperModel(self.cfg.whisper_model, device="cpu", compute_type="int8")
            r = sr.Recognizer()
            with sr.Microphone() as mic:
                r.adjust_for_ambient_noise(mic, duration=0.5)
                audio = r.listen(mic, timeout=timeout, phrase_time_limit=phrase_time)
            wav = audio.get_wav_data()
            import io
            segments, _ = self._model.transcribe(io.BytesIO(wav), beam_size=1, language=None)
            return " ".join(s.text for s in segments).strip().lower()
        except Exception as e:
            log.debug("STT whisper failed (%s); falling back to google", e)
            old = self.cfg.stt_provider; self.cfg.stt_provider = "google"
            try: return self.listen(timeout, phrase_time)
            finally: self.cfg.stt_provider = old
        finally:
            self._set_state("idle")
