import { type MutableRefObject, useCallback, useEffect, useRef, useState } from "react";
import type { HudTheme } from "../panels/KeysThemePanel";
import type { ActivityTag, ChatTurn, OrbState } from "../types";
import { RealtimeVoiceClient } from "../voice/realtimeClient";
import { VOICE_PRESETS, safeParseJson } from "./useCoreConnection";

type SpeechRecLike = {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((ev: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: ((ev: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
};

type MicOwner = "idle" | "once" | "live" | "wake" | "barge_in" | "duplex";

const STOP_PHRASE_RE = /\b(?:sprite\s+stop|stop\s+talking|hold\s+on|stop|wait|quiet|enough|ruko|bas|aapu)\b/i;

export function isStopPhrase(text: string): boolean {
  return STOP_PHRASE_RE.test(text.trim());
}

function stripForSpeech(text: string): string {
  return text
    .replace(/[\u{10000}-\u{10ffff}\u2600-\u27bf\ufe0f]/gu, "")
    .replace(/[*_`#]+/g, "")
    .replace(/https?:\/\/\S+/g, "link")
    .replace(/\s+/g, " ")
    .trim();
}

function getSpeechRecCtor(): (new () => SpeechRecLike) | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as {
    SpeechRecognition?: new () => SpeechRecLike;
    webkitSpeechRecognition?: new () => SpeechRecLike;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export interface UseVoiceControlsOptions {
  connected: boolean;
  voicePreset: string;
  tokenRef: MutableRefObject<string | null>;
  inFlightRef: MutableRefObject<boolean>;
  onSetOrbState: (state: OrbState) => void;
  onSetTheme: (theme: HudTheme) => void;
  onSetVoicePreset: (preset: string) => void;
  onTranscriptCommand: (text: string) => void;
  onInterruptChat?: () => void;
  appendTurn: (turn: ChatTurn) => void;
  mergeDuplexTranscript: (role: "user" | "sprite", text: string, provider: "gemini" | "openai") => void;
  pushAudit: (eventType: string, state: OrbState, summary: string, act?: ActivityTag) => void;
}

export function useVoiceControls({
  connected,
  voicePreset,
  tokenRef,
  inFlightRef,
  onSetOrbState,
  onSetTheme,
  onSetVoicePreset,
  onTranscriptCommand,
  onInterruptChat,
  appendTurn,
  mergeDuplexTranscript,
  pushAudit,
}: UseVoiceControlsOptions) {
  const activeVoice = VOICE_PRESETS.find((v) => v.id === voicePreset) ?? VOICE_PRESETS[0];
  const voiceProfile = activeVoice.tts;

  const [ttsEnabled, setTtsEnabled] = useState(true);
  const [liveTalk, setLiveTalk] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [listening, setListening] = useState(false);
  const [wakeOn, setWakeOn] = useState(false);
  const [opencvOn, setOpencvOn] = useState(false);
  const [lang, setLang] = useState("en-IN");
  const [duplexProvider, setDuplexProvider] = useState<"gemini" | "openai">("gemini");
  const [duplexState, setDuplexState] = useState<"idle" | "connecting" | "live" | "error">("idle");
  const [audioLevel, setAudioLevel] = useState(0);

  const duplexClientRef = useRef<RealtimeVoiceClient | null>(null);
  const duplexActiveRef = useRef(false);
  duplexActiveRef.current = duplexState === "live" || duplexState === "connecting";

  // Single-owner mic state machine: strictly ONE SpeechRecognition instance ever lives in recRef.
  const recRef = useRef<SpeechRecLike | null>(null);
  const micOwnerRef = useRef<MicOwner>("idle");
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const audioUrlRef = useRef<string | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const meterRafRef = useRef<number | null>(null);
  const liveTalkRef = useRef(false);
  const speakingRef = useRef(false);
  const debounceTimerRef = useRef<number | null>(null);
  const pendingTranscriptRef = useRef("");
  const startListenRef = useRef<(() => void) | null>(null);
  const interruptRef = useRef<() => void>(() => {});
  liveTalkRef.current = liveTalk;
  speakingRef.current = speaking;

  const stopMeter = useCallback(() => {
    if (meterRafRef.current !== null) {
      cancelAnimationFrame(meterRafRef.current);
      meterRafRef.current = null;
    }
    if (audioCtxRef.current) {
      void audioCtxRef.current.close().catch((err: unknown) => {
        console.warn("AudioContext close warning:", err);
      });
      audioCtxRef.current = null;
    }
    setAudioLevel(0);
  }, []);

  const attachAudioElementMeter = useCallback(
    (audio: HTMLAudioElement) => {
      stopMeter();
      if (typeof window === "undefined") return;
      const Ctx = (window as unknown as { AudioContext?: typeof AudioContext; webkitAudioContext?: typeof AudioContext }).AudioContext ??
        (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!Ctx) return;
      try {
        const ctx = new Ctx();
        const source = ctx.createMediaElementSource(audio);
        const analyser = ctx.createAnalyser();
        analyser.fftSize = 128;
        source.connect(analyser);
        analyser.connect(ctx.destination);
        audioCtxRef.current = ctx;
        const bins = new Uint8Array(analyser.frequencyBinCount);
        let lastUpdate = 0;
        const tick = (ts: number) => {
          if (!audioRef.current) {
            setAudioLevel(0);
            return;
          }
          if (ts - lastUpdate >= 60) {
            analyser.getByteFrequencyData(bins);
            let sum = 0;
            for (let i = 0; i < bins.length; i += 1) sum += bins[i];
            const level = Math.min(1, sum / (bins.length * 140));
            setAudioLevel(Number(level.toFixed(2)));
            lastUpdate = ts;
          }
          meterRafRef.current = requestAnimationFrame(tick);
        };
        meterRafRef.current = requestAnimationFrame(tick);
      } catch (err) {
        console.warn("TTS audio level meter unavailable:", err);
        setAudioLevel(0);
      }
    },
    [stopMeter],
  );

  const releaseRecognizer = useCallback(() => {
    const rec = recRef.current;
    recRef.current = null;
    micOwnerRef.current = "idle";
    if (!rec) return;
    rec.onresult = null;
    rec.onerror = null;
    rec.onend = null;
    try {
      rec.stop();
    } catch (err) {
      console.warn("SpeechRecognition stop warning:", err);
    }
  }, []);

  const stopSpeaking = useCallback(() => {
    if (debounceTimerRef.current !== null) {
      window.clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    pendingTranscriptRef.current = "";
    stopMeter();
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current = null;
    }
    if (audioUrlRef.current) {
      URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (err) {
        console.warn("speechSynthesis cancel warning:", err);
      }
    }
    setSpeaking(false);
    onSetOrbState("IDLE");
  }, [onSetOrbState, stopMeter]);

  const interruptAll = useCallback(() => {
    const hadActivity = speakingRef.current || inFlightRef.current;
    stopSpeaking();
    onInterruptChat?.();
    if (micOwnerRef.current === "barge_in") {
      releaseRecognizer();
      setListening(false);
    }
    if (hadActivity) {
      pushAudit("voice_barge_in", "IDLE", "Speech/chat interrupted");
    }
    if (liveTalkRef.current && startListenRef.current) {
      window.setTimeout(() => startListenRef.current?.(), 300);
    }
  }, [inFlightRef, onInterruptChat, pushAudit, releaseRecognizer, stopSpeaking]);

  interruptRef.current = interruptAll;

  const speakFallbackBrowser = useCallback(
    (cleanText: string, onDone: () => void) => {
      if (typeof window === "undefined" || !("speechSynthesis" in window)) {
        onDone();
        return;
      }
      try {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(cleanText);
        utter.lang = lang;
        utter.rate = 1.02;
        utter.onstart = () => {
          setSpeaking(true);
          onSetOrbState("SPEAKING");
        };
        utter.onend = onDone;
        utter.onerror = (ev) => {
          console.warn("Browser TTS error:", ev.error);
          onDone();
        };
        window.speechSynthesis.speak(utter);
      } catch (err) {
        console.warn("Browser TTS unavailable:", err);
        onDone();
      }
    },
    [lang, onSetOrbState],
  );

  const speak = useCallback(
    (text: string) => {
      const cleanText = stripForSpeech(text);
      const afterSpeak = () => {
        stopMeter();
        setSpeaking(false);
        onSetOrbState("IDLE");
        if (micOwnerRef.current === "barge_in") {
          releaseRecognizer();
          setListening(false);
        }
        if (liveTalkRef.current && startListenRef.current) {
          window.setTimeout(() => startListenRef.current?.(), 180);
        }
      };
      if (!ttsEnabled || !cleanText || duplexActiveRef.current) {
        afterSpeak();
        return;
      }
      stopSpeaking();
      void (async () => {
        try {
          const res = await fetch("/api/v1/tts", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text: cleanText, lang, voice: voiceProfile }),
          });
          if (!res.ok) throw new Error(`tts_${res.status}`);
          const blob = await res.blob();
          const url = URL.createObjectURL(blob);
          audioUrlRef.current = url;
          const audio = new Audio(url);
          audioRef.current = audio;
          audio.onplay = () => {
            setSpeaking(true);
            onSetOrbState("SPEAKING");
            attachAudioElementMeter(audio);
          };
          audio.onended = () => {
            if (audioUrlRef.current === url) {
              URL.revokeObjectURL(url);
              audioUrlRef.current = null;
            }
            audioRef.current = null;
            afterSpeak();
          };
          audio.onerror = () => {
            audioRef.current = null;
            stopMeter();
            speakFallbackBrowser(cleanText, afterSpeak);
          };
          await audio.play();
        } catch (err) {
          console.warn("Server TTS failed, falling back to browser TTS:", err);
          speakFallbackBrowser(cleanText, afterSpeak);
        }
      })();
    },
    [ttsEnabled, lang, voiceProfile, stopSpeaking, stopMeter, attachAudioElementMeter, releaseRecognizer, speakFallbackBrowser, onSetOrbState],
  );

  const acquireRecognizer = useCallback(
    (owner: Exclude<MicOwner, "idle" | "duplex">) => {
      const ctor = getSpeechRecCtor();
      if (!ctor) return null;
      releaseRecognizer();
      const rec = new ctor();
      rec.lang = lang;
      rec.interimResults = owner === "barge_in";
      rec.continuous = owner === "wake" || owner === "live" || owner === "barge_in";
      rec.onresult = (ev) => {
        if (duplexActiveRef.current) return;
        const last = ev.results[ev.results.length - 1] as unknown as { 0?: { transcript?: string } };
        const latestHeard = String(last?.[0]?.transcript ?? "").trim();

        // Single-owner barge-in: stop speech/chat immediately on stop phrases even while live/wake owns the mic.
        if ((speakingRef.current || inFlightRef.current) && latestHeard && isStopPhrase(latestHeard)) {
          interruptRef.current();
          return;
        }
        if (owner === "barge_in" || inFlightRef.current || speakingRef.current) return;

        let combined = "";
        for (let i = 0; i < ev.results.length; i += 1) {
          const r = ev.results[i] as unknown as { isFinal?: boolean; 0?: { transcript?: string } };
          if (r?.isFinal !== false && r?.[0]?.transcript) combined += ` ${String(r[0].transcript)}`;
        }
        const transcript = combined.trim();
        if (!transcript) return;
        if (owner === "wake" && !/(sprite|spidey|spide|jarvis)/i.test(transcript)) return;

        pendingTranscriptRef.current = transcript;
        if (debounceTimerRef.current !== null) window.clearTimeout(debounceTimerRef.current);
        debounceTimerRef.current = window.setTimeout(() => {
          debounceTimerRef.current = null;
          const finalUtter = pendingTranscriptRef.current.trim();
          pendingTranscriptRef.current = "";
          if (!finalUtter || inFlightRef.current) return;
          if (owner === "live") {
            setListening(false);
            releaseRecognizer();
          }
          onTranscriptCommand(finalUtter);
        }, 1200);
      };
      rec.onerror = (ev) => {
        if (ev.error !== "no-speech" && ev.error !== "aborted") {
          console.warn(`Mic error (${owner}):`, ev.error);
          pushAudit("voice_error", "IDLE", `Mic error (${owner}): ${ev.error}`);
        }
      };
      rec.onend = () => {
        if (recRef.current !== rec) return;
        recRef.current = null;
        micOwnerRef.current = "idle";
        setListening(false);
        if (owner === "once") onSetOrbState("IDLE");
      };
      recRef.current = rec;
      micOwnerRef.current = owner;
      try {
        rec.start();
        return rec;
      } catch (err) {
        console.warn(`SpeechRecognition start failed (${owner}):`, err);
        pushAudit("voice_error", "IDLE", `Mic start failed (${owner})`);
        releaseRecognizer();
        return null;
      }
    },
    [lang, inFlightRef, onTranscriptCommand, pushAudit, releaseRecognizer, onSetOrbState],
  );

  const toggleMic = useCallback(
    (mode: "once" | "wake" | "live") => {
      if (!getSpeechRecCtor()) {
        appendTurn({ id: `v-${Date.now()}`, role: "sprite", text: "Mic unavailable in this window.", model: "voice" });
        return;
      }
      const sameModeActive =
        (listening || liveTalk || wakeOn) &&
        recRef.current &&
        (mode === "once" || (mode === "live" && liveTalk) || (mode === "wake" && wakeOn));
      if (sameModeActive) {
        setWakeOn(false);
        setLiveTalk(false);
        setListening(false);
        releaseRecognizer();
        stopSpeaking();
        return;
      }
      if (duplexActiveRef.current) {
        duplexClientRef.current?.stop();
        duplexActiveRef.current = false;
        setDuplexState("idle");
      }
      stopSpeaking();
      const started = acquireRecognizer(mode);
      setWakeOn(Boolean(started && mode === "wake"));
      setLiveTalk(Boolean(started && mode === "live"));
      setListening(Boolean(started));
      onSetOrbState(started ? "LISTENING" : "IDLE");
    },
    [listening, liveTalk, wakeOn, appendTurn, releaseRecognizer, stopSpeaking, acquireRecognizer, onSetOrbState],
  );

  startListenRef.current = () => {
    if (!liveTalkRef.current || listening || inFlightRef.current || speakingRef.current) return;
    if (micOwnerRef.current !== "idle") return;
    const started = acquireRecognizer("live");
    if (started) {
      setListening(true);
      onSetOrbState("LISTENING");
    }
  };

  // Single-owner barge-in: only acquire a barge_in listener when the mic is idle (never spawn a second ear).
  useEffect(() => {
    if (!speaking || duplexActiveRef.current) {
      if (micOwnerRef.current === "barge_in") {
        releaseRecognizer();
        setListening(false);
      }
      return;
    }
    if (micOwnerRef.current === "idle") {
      acquireRecognizer("barge_in");
    }
    return () => {
      if (micOwnerRef.current === "barge_in") {
        releaseRecognizer();
        setListening(false);
      }
    };
  }, [speaking, acquireRecognizer, releaseRecognizer]);

  const toggleOpenCV = useCallback(async () => {
    const next = !opencvOn;
    const url = next ? "/api/v1/gestures/start" : "/api/v1/gestures/stop";
    try {
      const res = await fetch(url, {
        method: "POST",
        headers: { Authorization: `Bearer ${tokenRef.current}` },
      });
      const data = await safeParseJson(res);
      if (data.ok) {
        setOpencvOn(Boolean(data.running ?? next));
        appendTurn({
          id: `cv-${Date.now()}`,
          role: "sprite",
          text: String(data.message || (next ? "OpenCV camera opened." : "OpenCV camera closed.")),
          model: "opencv-cpu",
        });
      } else {
        appendTurn({
          id: `cv-${Date.now()}`,
          role: "sprite",
          text: `OpenCV error: ${String(data.error || "failed")}`,
          model: "opencv-cpu",
        });
      }
    } catch (err) {
      appendTurn({ id: `cv-${Date.now()}`, role: "sprite", text: `OpenCV request failed: ${String(err)}`, model: "error" });
    }
  }, [opencvOn, tokenRef, appendTurn]);

  const toggleDuplex = useCallback(() => {
    if (duplexState === "live" || duplexState === "connecting") {
      duplexClientRef.current?.stop();
      micOwnerRef.current = "idle";
      setDuplexState("idle");
      onSetOrbState("IDLE");
      setSpeaking(false);
      setAudioLevel(0);
      return;
    }
    if (!connected) {
      appendTurn({ id: `dxo-${Date.now()}`, role: "sprite", text: "Core API is offline on port 8000 — start SpriteAssistant first.", model: "offline" });
      return;
    }
    releaseRecognizer();
    duplexActiveRef.current = true;
    micOwnerRef.current = "duplex";
    setLiveTalk(false);
    setWakeOn(false);
    setListening(false);
    stopSpeaking();
    const client = duplexClientRef.current ?? new RealtimeVoiceClient();
    duplexClientRef.current = client;
    const voice = duplexProvider === "gemini" ? activeVoice.gemini : activeVoice.openai;
    void client.start(duplexProvider, voice, {
      onStatus: (st, detail) => {
        if (st === "live") {
          duplexActiveRef.current = true;
          micOwnerRef.current = "duplex";
          setDuplexState("live");
          onSetOrbState("LISTENING");
        } else if (st === "connecting") {
          duplexActiveRef.current = true;
          micOwnerRef.current = "duplex";
          setDuplexState("connecting");
          onSetOrbState("THINKING");
        } else if (st === "error") {
          duplexActiveRef.current = false;
          micOwnerRef.current = "idle";
          setDuplexState("error");
          onSetOrbState("IDLE");
          appendTurn({ id: `dx-${Date.now()}`, role: "sprite", text: detail ?? "Realtime voice error.", model: duplexProvider });
        } else {
          duplexActiveRef.current = false;
          micOwnerRef.current = "idle";
          setDuplexState("idle");
          onSetOrbState("IDLE");
        }
      },
      onSpeaking: (active) => {
        setSpeaking(active);
        onSetOrbState(active ? "SPEAKING" : "LISTENING");
      },
      onTranscript: (role, text) => {
        if (!text.trim()) return;
        mergeDuplexTranscript(role, text, duplexProvider);
      },
      onTheme: onSetTheme,
      onVoiceChange: (preset) => {
        if (VOICE_PRESETS.some((v) => v.id === preset)) onSetVoicePreset(preset);
      },
    });
  }, [connected, duplexProvider, duplexState, activeVoice, releaseRecognizer, stopSpeaking, onSetOrbState, onSetTheme, onSetVoicePreset, appendTurn, mergeDuplexTranscript]);

  const stopAllVoice = useCallback(() => {
    duplexClientRef.current?.stop();
    duplexActiveRef.current = false;
    setDuplexState("idle");
    releaseRecognizer();
    stopSpeaking();
    setLiveTalk(false);
    setListening(false);
    setWakeOn(false);
  }, [releaseRecognizer, stopSpeaking]);

  useEffect(() => {
    return () => {
      if (debounceTimerRef.current !== null) window.clearTimeout(debounceTimerRef.current);
      stopMeter();
      duplexClientRef.current?.stop();
      releaseRecognizer();
    };
  }, [releaseRecognizer, stopMeter]);

  return {
    activeVoice,
    ttsEnabled,
    setTtsEnabled,
    liveTalk,
    speaking,
    speakingRef,
    listening,
    wakeOn,
    opencvOn,
    lang,
    setLang,
    duplexProvider,
    setDuplexProvider,
    duplexState,
    audioLevel,
    speak,
    stopSpeaking,
    interruptAll,
    toggleMic,
    toggleOpenCV,
    toggleDuplex,
    stopAllVoice,
  };
}
