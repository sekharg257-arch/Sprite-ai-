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

function stripForSpeech(text: string): string {
  return text
    .replace(/[\u{10000}-\u{10ffff}\u2600-\u27bf\ufe0f]/gu, "")
    .replace(/[*_`#]+/g, "")
    .replace(/https?:\/\/\S+/g, "link")
    .replace(/\s+/g, " ")
    .trim();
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

  const duplexClientRef = useRef<RealtimeVoiceClient | null>(null);
  const duplexActiveRef = useRef(false);
  duplexActiveRef.current = duplexState === "live" || duplexState === "connecting";
  const recRef = useRef<SpeechRecLike | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const audioUrlRef = useRef<string | null>(null);
  const liveTalkRef = useRef(false);
  const speakingRef = useRef(false);
  const debounceTimerRef = useRef<number | null>(null);
  const pendingTranscriptRef = useRef("");
  const startListenRef = useRef<(() => void) | null>(null);
  liveTalkRef.current = liveTalk;
  speakingRef.current = speaking;

  const stopSpeaking = useCallback(() => {
    if (debounceTimerRef.current !== null) {
      window.clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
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
      } catch {
        // Ignore unavailable TTS
      }
    }
    setSpeaking(false);
    onSetOrbState("IDLE");
  }, [onSetOrbState]);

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
        utter.onerror = onDone;
        window.speechSynthesis.speak(utter);
      } catch {
        onDone();
      }
    },
    [lang, onSetOrbState],
  );

  const speak = useCallback(
    (text: string) => {
      const cleanText = stripForSpeech(text);
      const afterSpeak = () => {
        setSpeaking(false);
        onSetOrbState("IDLE");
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
            speakFallbackBrowser(cleanText, afterSpeak);
          };
          await audio.play();
        } catch {
          speakFallbackBrowser(cleanText, afterSpeak);
        }
      })();
    },
    [ttsEnabled, lang, voiceProfile, stopSpeaking, speakFallbackBrowser, onSetOrbState],
  );

  const toggleMic = useCallback(
    (mode: "once" | "wake" | "live") => {
      const ctor =
        (window as unknown as { SpeechRecognition?: new () => SpeechRecLike; webkitSpeechRecognition?: new () => SpeechRecLike }).SpeechRecognition ??
        (window as unknown as { webkitSpeechRecognition?: new () => SpeechRecLike }).webkitSpeechRecognition;
      if (!ctor) {
        appendTurn({ id: `v-${Date.now()}`, role: "sprite", text: "Mic unavailable in this window.", model: "voice" });
        return;
      }
      if ((listening || liveTalk || wakeOn) && recRef.current && (mode === "once" || (mode === "live" && liveTalk) || (mode === "wake" && wakeOn))) {
        setWakeOn(false);
        setLiveTalk(false);
        setListening(false);
        recRef.current.stop();
        stopSpeaking();
        return;
      }
      // Strictly mutually exclusive: stop Duplex Voice so two models/voices NEVER play together
      if (duplexActiveRef.current) {
        duplexClientRef.current?.stop();
        duplexActiveRef.current = false;
        setDuplexState("idle");
      }
      stopSpeaking();
      const rec = new ctor();
      rec.lang = lang;
      rec.interimResults = false;
      rec.continuous = mode === "wake" || mode === "live";
      rec.onresult = (ev) => {
        if (duplexActiveRef.current || inFlightRef.current || speakingRef.current) return;
        let combined = "";
        for (let i = 0; i < ev.results.length; i += 1) {
          const r = ev.results[i] as unknown as { isFinal?: boolean; 0?: { transcript?: string } };
          if (r?.isFinal !== false && r?.[0]?.transcript) combined += ` ${String(r[0].transcript)}`;
        }
        const transcript = combined.trim();
        if (!transcript) return;
        if (mode === "wake" && !/(sprite|spidey|spide|jarvis)/i.test(transcript)) return;
        pendingTranscriptRef.current = transcript;
        if (debounceTimerRef.current !== null) window.clearTimeout(debounceTimerRef.current);
        debounceTimerRef.current = window.setTimeout(() => {
          debounceTimerRef.current = null;
          const finalUtter = pendingTranscriptRef.current.trim();
          pendingTranscriptRef.current = "";
          if (!finalUtter || inFlightRef.current) return;
          if (mode === "live") {
            setListening(false);
            try {
              rec.stop();
            } catch {
              // Ignore
            }
          }
          onTranscriptCommand(finalUtter);
        }, 1200);
      };
      rec.onerror = (ev) => {
        if (ev.error !== "no-speech" && ev.error !== "aborted") pushAudit("voice_error", "IDLE", `Mic error: ${ev.error}`);
      };
      rec.onend = () => {
        setListening(false);
        if (mode === "once") onSetOrbState("IDLE");
      };
      recRef.current = rec;
      setWakeOn(mode === "wake");
      setLiveTalk(mode === "live");
      setListening(true);
      onSetOrbState("LISTENING");
      rec.start();
    },
    [lang, listening, liveTalk, wakeOn, inFlightRef, appendTurn, onTranscriptCommand, pushAudit, stopSpeaking, onSetOrbState],
  );

  startListenRef.current = () => {
    if (!liveTalkRef.current || listening || inFlightRef.current || speakingRef.current) return;
    toggleMic("live");
  };

  // Say "stop" or press Esc while Sprite is talking to cut it off.
  useEffect(() => {
    if (!speaking) return;
    let done = false;
    const interrupt = () => {
      if (done) return;
      done = true;
      stopSpeaking();
      window.setTimeout(() => startListenRef.current?.(), 400);
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") interrupt();
    };
    window.addEventListener("keydown", onKey);
    const w = window as unknown as {
      SpeechRecognition?: new () => SpeechRecLike;
      webkitSpeechRecognition?: new () => SpeechRecLike;
    };
    const ctor = w.SpeechRecognition ?? w.webkitSpeechRecognition;
    const ear = ctor ? new ctor() : null;
    if (ear) {
      ear.lang = lang;
      ear.continuous = true;
      ear.interimResults = true;
      ear.onresult = (ev) => {
        const last = ev.results[ev.results.length - 1] as unknown as { 0?: { transcript?: string } };
        const heard = String(last?.[0]?.transcript ?? "").trim().toLowerCase();
        if (/^(sprite[ ,]*)?(stop|wait|enough)[.!]?$/.test(heard)) interrupt();
      };
      ear.onerror = () => {};
      ear.onend = () => {};
      try {
        ear.start();
      } catch {
        // Another listener is active; Esc still works
      }
    }
    return () => {
      window.removeEventListener("keydown", onKey);
      ear?.stop();
    };
  }, [speaking, lang, stopSpeaking]);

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
      setDuplexState("idle");
      onSetOrbState("IDLE");
      setSpeaking(false);
      return;
    }
    if (!connected) {
      appendTurn({ id: `dxo-${Date.now()}`, role: "sprite", text: "Core API is offline on port 8000 — start SpriteAssistant first.", model: "offline" });
      return;
    }
    recRef.current?.stop();
    recRef.current = null;
    duplexActiveRef.current = true;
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
          setDuplexState("live");
          onSetOrbState("LISTENING");
        } else if (st === "connecting") {
          duplexActiveRef.current = true;
          setDuplexState("connecting");
          onSetOrbState("THINKING");
        } else if (st === "error") {
          duplexActiveRef.current = false;
          setDuplexState("error");
          onSetOrbState("IDLE");
          appendTurn({ id: `dx-${Date.now()}`, role: "sprite", text: detail ?? "Realtime voice error.", model: duplexProvider });
        } else {
          duplexActiveRef.current = false;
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
  }, [connected, duplexProvider, duplexState, activeVoice, stopSpeaking, onSetOrbState, onSetTheme, onSetVoicePreset, appendTurn, mergeDuplexTranscript]);

  const stopAllVoice = useCallback(() => {
    duplexClientRef.current?.stop();
    duplexActiveRef.current = false;
    setDuplexState("idle");
    recRef.current?.stop();
    recRef.current = null;
    stopSpeaking();
    setLiveTalk(false);
    setListening(false);
    setWakeOn(false);
  }, [stopSpeaking]);

  useEffect(() => {
    return () => {
      if (debounceTimerRef.current !== null) window.clearTimeout(debounceTimerRef.current);
      duplexClientRef.current?.stop();
      recRef.current?.stop();
    };
  }, []);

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
    speak,
    stopSpeaking,
    toggleMic,
    toggleOpenCV,
    toggleDuplex,
    stopAllVoice,
  };
}
