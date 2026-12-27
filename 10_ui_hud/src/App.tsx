import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApprovalModal } from "./hitl/ApprovalModal";
import { KillSwitchBar } from "./hitl/KillSwitchBar";
import { OrbCanvas } from "./orb/OrbCanvas";
import { type ApiKeyStatus, type HudTheme, KeysThemePanel } from "./panels/KeysThemePanel";
import { type EngineSummary, type RepoEngineItem, RepoEnginesPanel } from "./panels/RepoEnginesPanel";
import { type IngestedRepo, type RepoUsageMode, RepoUpdatePanel } from "./panels/RepoUpdatePanel";
import { type SelfDevDraft, SelfDevPanel, type SelfDevRecord } from "./panels/SelfDevPanel";
import { AuditTimeline } from "./timeline/AuditTimeline";
import { MemoryInspector } from "./timeline/MemoryInspector";
import { SkillDrawer } from "./timeline/SkillDrawer";
import { RealtimeVoiceClient } from "./voice/realtimeClient";
import type {
  ActivityTag,
  AuditEntry,
  ChatTurn,
  MemoryFact,
  OrbState,
  SkillSummary,
  TelemetryData,
  ToolProposal,
} from "./types";

const ORB_STATES: OrbState[] = ["IDLE", "LISTENING", "THINKING", "SPEAKING", "EXECUTING"];
const QUICK_ACTIONS = [
  "System status",
  "Engine status",
  "List windows",
  "Take screenshot",
  "Open WhatsApp",
  "Play lofi beats",
];
const LANGUAGES = [
  { code: "en-IN", label: "EN-IN" },
  { code: "en-US", label: "EN-US" },
  { code: "hi-IN", label: "हिन्दी" },
  { code: "te-IN", label: "తెలుగు" },
  { code: "ta-IN", label: "தமிழ்" },
  { code: "kn-IN", label: "ಕನ್ನಡ" },
  { code: "ml-IN", label: "മലയാളം" },
];
const VOICE_PRESETS = [
  { id: "neerja_aoede", label: "Neerja / Aoede (Female IN)", tts: "en-IN", gemini: "Aoede", openai: "coral" },
  { id: "prabhat_puck", label: "Prabhat / Puck (Male IN)", tts: "en-IN-male", gemini: "Puck", openai: "echo" },
  { id: "ryan_charon", label: "Ryan / Charon (JARVIS UK)", tts: "en-GB-jarvis", gemini: "Charon", openai: "alloy" },
  { id: "ava_kore", label: "Ava / Kore (Female US)", tts: "en-US", gemini: "Kore", openai: "sage" },
  { id: "fenrir_verse", label: "Fenrir / Verse (Bold Male)", tts: "en-GB-jarvis", gemini: "Fenrir", openai: "verse" },
];

type DrawerTab = "engines" | "selfdev" | "skills" | "memory" | "repos" | "keys" | "audit";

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

function canonicalJson(val: unknown): string {
  if (val === null || typeof val !== "object") return JSON.stringify(val);
  if (Array.isArray(val)) return `[${val.map(canonicalJson).join(",")}]`;
  const entries = Object.entries(val as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b));
  return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonicalJson(v)}`).join(",")}}`;
}

async function sha256Hex(text: string): Promise<string> {
  const bytes = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

async function safeParseJson(res: Response): Promise<Record<string, unknown>> {
  const raw = await res.text();
  try {
    const parsed = JSON.parse(raw);
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : { ok: false, error: raw };
  } catch {
    return { ok: false, error: `HTTP ${res.status}: ${raw.slice(0, 220) || "empty response"}` };
  }
}

export function App() {
  const [orbState, setOrbState] = useState<OrbState>("IDLE");
  const [activity, setActivity] = useState<ActivityTag>("NONE");
  const [killed, setKilled] = useState(false);
  const [connected, setConnected] = useState(false);
  const [ollamaOk, setOllamaOk] = useState(false);
  const [online, setOnline] = useState(false);
  const [activeModel, setActiveModel] = useState("qwen3.5:2b");
  const [availableModels, setAvailableModels] = useState<string[]>(["qwen3.5:2b"]);
  const [routingMode, setRoutingMode] = useState<"hybrid" | "offline">("hybrid");
  const [telemetry, setTelemetry] = useState<TelemetryData>({});
  const [sessionToken, setSessionToken] = useState<string | null>(null);
  const [proposal, setProposal] = useState<ToolProposal | null>(null);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [skills, setSkills] = useState<SkillSummary[]>([]);
  const [facts, setFacts] = useState<MemoryFact[]>([]);
  const [repos, setRepos] = useState<IngestedRepo[]>([]);
  const [repoBusy, setRepoBusy] = useState(false);
  const [repoMsg, setRepoMsg] = useState("");
  const [repoMode, setRepoMode] = useState<RepoUsageMode>("all");
  const [maxActiveSkills, setMaxActiveSkills] = useState(8);
  const [numCtx, setNumCtx] = useState(2048);
  const [pinnedRepos, setPinnedRepos] = useState<string[]>([]);
  const [engines, setEngines] = useState<RepoEngineItem[]>([]);
  const [engineSummary, setEngineSummary] = useState<EngineSummary | null>(null);
  const [engineMsg, setEngineMsg] = useState("");
  const [selfDevFiles, setSelfDevFiles] = useState<string[]>([]);
  const [selfDevDraft, setSelfDevDraft] = useState<SelfDevDraft | null>(null);
  const [selfDevHistory, setSelfDevHistory] = useState<SelfDevRecord[]>([]);
  const [selfDevBusy, setSelfDevBusy] = useState(false);
  const [selfDevMsg, setSelfDevMsg] = useState("");
  const [apiKeys, setApiKeys] = useState<ApiKeyStatus[]>([]);
  const [realtimeReady, setRealtimeReady] = useState<{ gemini: boolean; openai: boolean }>({ gemini: false, openai: false });
  const [theme, setTheme] = useState<HudTheme>("spiderman");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [rightTab, setRightTab] = useState<DrawerTab>("engines");
  const [showTranscript, setShowTranscript] = useState(true);
  const [showSystem, setShowSystem] = useState(true);
  const [showQuickMenu, setShowQuickMenu] = useState(false);
  const [clock, setClock] = useState(() => new Date());
  const [turns, setTurns] = useState<ChatTurn[]>([
    {
      id: "welcome",
      role: "sprite",
      text: "Tap Duplex Voice for real-time natural conversation, or type below.",
      model: "core",
    },
  ]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [ttsEnabled, setTtsEnabled] = useState(true);
  const [voicePreset, setVoicePreset] = useState("neerja_aoede");
  const activeVoice = VOICE_PRESETS.find((v) => v.id === voicePreset) ?? VOICE_PRESETS[0];
  const voiceProfile = activeVoice.tts;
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
  const feedRef = useRef<HTMLDivElement | null>(null);
  const recRef = useRef<SpeechRecLike | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const audioUrlRef = useRef<string | null>(null);
  const liveTalkRef = useRef(false);
  const inFlightRef = useRef(false);
  const speakingRef = useRef(false);
  const lastSentRef = useRef<{ text: string; ts: number }>({ text: "", ts: 0 });
  const debounceTimerRef = useRef<number | null>(null);
  const pendingTranscriptRef = useRef("");
  const startListenRef = useRef<(() => void) | null>(null);
  const tokenRef = useRef<string | null>(null);
  tokenRef.current = sessionToken;
  liveTalkRef.current = liveTalk;
  speakingRef.current = speaking;

  const pushAudit = useCallback((eventType: string, state: OrbState, summary: string, act: ActivityTag = "NONE") => {
    setAudit((prev) => [
      {
        event_id: `${Date.now()}-${Math.random().toString(16).slice(2, 6)}`,
        event_type: eventType,
        orb_state: state,
        activity: act,
        summary,
        ts: new Date().toISOString(),
      },
      ...prev.slice(0, 29),
    ]);
  }, []);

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
    setOrbState("IDLE");
  }, []);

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
          setOrbState("SPEAKING");
        };
        utter.onend = onDone;
        utter.onerror = onDone;
        window.speechSynthesis.speak(utter);
      } catch {
        onDone();
      }
    },
    [lang],
  );

  const speak = useCallback(
    (text: string) => {
      const cleanText = stripForSpeech(text);
      const afterSpeak = () => {
        setSpeaking(false);
        setOrbState("IDLE");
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
            setOrbState("SPEAKING");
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
    [ttsEnabled, lang, voiceProfile, stopSpeaking, speakFallbackBrowser],
  );

  const refreshPanels = useCallback(async () => {
    try {
      const [skRes, memRes, telRes, repRes, keyRes, engRes, sdFilesRes, sdHistRes] = await Promise.all([
        fetch("/api/v1/skills"),
        fetch("/api/v1/memory"),
        fetch("/api/v1/telemetry"),
        fetch("/api/v1/repos"),
        fetch("/api/v1/keys"),
        fetch("/api/v1/engines"),
        fetch("/api/v1/self-dev/files"),
        fetch("/api/v1/self-dev/history"),
      ]);
      if (skRes.ok) setSkills((await skRes.json()).skills ?? []);
      if (memRes.ok) setFacts((await memRes.json()).facts ?? []);
      if (telRes.ok) {
        const d = await telRes.json();
        setTelemetry(d);
        if (typeof d.online === "boolean") setOnline(d.online);
      }
      if (repRes.ok) setRepos((await repRes.json()).repos ?? []);
      if (keyRes.ok) setApiKeys((await keyRes.json()).keys ?? []);
      if (engRes.ok) {
        const d = await engRes.json();
        setEngines(Array.isArray(d.engines) ? d.engines : []);
        if (d.summary) setEngineSummary(d.summary as EngineSummary);
      }
      if (sdFilesRes.ok) setSelfDevFiles((await sdFilesRes.json()).files ?? []);
      if (sdHistRes.ok) setSelfDevHistory((await sdHistRes.json()).history ?? []);
    } catch {
      // Offline preview
    }
  }, []);

  const connectCore = useCallback(async () => {
    try {
      const sr = await fetch("/api/v1/session");
      if (sr.ok) {
        const sd = await sr.json();
        if (sd?.token) setSessionToken(String(sd.token));
      }
      const hr = await fetch("/api/v1/health");
      if (!hr.ok) throw new Error("health_failed");
      const data = await hr.json();
      setConnected(true);
      setOllamaOk(Boolean(data.ollama_ok));
      setOnline(Boolean(data.online));
      setKilled(Boolean(data.killed));
      if (typeof data.active_model === "string") setActiveModel(data.active_model);
      if (Array.isArray(data.available_models) && data.available_models.length > 0) setAvailableModels(data.available_models);
      if (data.routing_mode === "offline" || data.routing_mode === "hybrid") setRoutingMode(data.routing_mode);
      if (["all", "smart", "pinned", "off"].includes(String(data.repo_mode))) setRepoMode(data.repo_mode as RepoUsageMode);
      if (typeof data.max_active_skills === "number") setMaxActiveSkills(data.max_active_skills);
      if (typeof data.num_ctx === "number") setNumCtx(data.num_ctx);
      if (typeof data.voice_preset === "string" && VOICE_PRESETS.some((v) => v.id === data.voice_preset)) {
        setVoicePreset(data.voice_preset);
      }
      if (Array.isArray(data.pinned_repos)) setPinnedRepos(data.pinned_repos.map((p: unknown) => String(p)));
      if (data.realtime_providers) {
        setRealtimeReady({ gemini: Boolean(data.realtime_providers.gemini), openai: Boolean(data.realtime_providers.openai) });
      }
      if (ORB_STATES.includes(data.orb_state as OrbState)) setOrbState(data.orb_state as OrbState);
      void refreshPanels();
    } catch {
      setConnected(false);
    }
  }, [refreshPanels]);

  useEffect(() => {
    const t = window.setInterval(() => setClock(new Date()), 30_000);
    return () => window.clearInterval(t);
  }, []);

  useEffect(() => {
    void connectCore();
    const retry = window.setInterval(() => {
      if (!connected) void connectCore();
    }, 5000);
    return () => window.clearInterval(retry);
  }, [connected, connectCore]);

  useEffect(() => {
    let ws: WebSocket | null = null;
    try {
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${window.location.host}/ws/hud`);
      ws.onmessage = (msg) => {
        try {
          const ev = JSON.parse(String(msg.data));
          if (ORB_STATES.includes(ev.orb_state as OrbState)) setOrbState(ev.orb_state as OrbState);
          if (typeof ev.activity === "string") setActivity(ev.activity as ActivityTag);
          pushAudit(
            String(ev.event_type ?? "event"),
            (ev.orb_state as OrbState) ?? "IDLE",
            JSON.stringify(ev.payload ?? {}).slice(0, 120),
            (ev.activity as ActivityTag) ?? "NONE",
          );
        } catch {
          // Ignore malformed frame
        }
      };
    } catch {
      // Offline preview
    }
    return () => ws?.close();
  }, [pushAudit]);

  useEffect(() => {
    feedRef.current?.scrollTo({ top: feedRef.current.scrollHeight, behavior: "smooth" });
  }, [turns]);

  const sendCommand = useCallback(
    async (rawText: string) => {
      const text = rawText.trim();
      if (!text || inFlightRef.current) return;
      const now = Date.now();
      if (text.toLowerCase() === lastSentRef.current.text && now - lastSentRef.current.ts < 3500) return;
      lastSentRef.current = { text: text.toLowerCase(), ts: now };
      inFlightRef.current = true;
      setShowQuickMenu(false);
      setTurns((prev) => [...prev.slice(-39), { id: `u-${now}`, role: "user", text }]);
      setInput("");
      setBusy(true);
      setOrbState("THINKING");
      try {
        let tok = tokenRef.current;
        if (!tok) {
          const sr = await fetch("/api/v1/session");
          if (sr.ok) {
            const sd = await sr.json();
            tok = String(sd.token ?? "");
            setSessionToken(tok);
            setConnected(true);
          }
        }
        const res = await fetch("/api/v1/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json", ...(tok ? { Authorization: `Bearer ${tok}` } : {}) },
          body: JSON.stringify({ prompt: text, adapter: "ollama" }),
        });
        const data = await safeParseJson(res);
        const replyText = String(data.reply ?? data.error ?? data.detail ?? "No reply received.");
        setTurns((prev) => [
          ...prev.slice(-39),
          {
            id: `s-${Date.now()}`,
            role: "sprite",
            text: replyText,
            tool: (data.tool as string | null) ?? null,
            model: String(data.model ?? activeModel),
          },
        ]);
        if (data.pending_proposal) setProposal(data.pending_proposal as ToolProposal);
        const vc = data.voice_change as { preset?: string } | undefined;
        if (vc?.preset && VOICE_PRESETS.some((v) => v.id === vc.preset)) {
          setVoicePreset(vc.preset);
        }
        if (data.theme_change === "spiderman" || data.theme_change === "stark" || data.theme_change === "obsidian") {
          setTheme(data.theme_change);
        }
        speak(replyText);
        void refreshPanels();
      } catch {
        setConnected(false);
        setTurns((prev) => [
          ...prev.slice(-39),
          {
            id: `e-${Date.now()}`,
            role: "sprite",
            text: "Core API is offline on port 8000. Double-click SpriteAssistant on your Desktop to restart it.",
            model: "offline",
          },
        ]);
      } finally {
        inFlightRef.current = false;
        setBusy(false);
        if (!speakingRef.current) setOrbState("IDLE");
      }
    },
    [activeModel, speak, refreshPanels],
  );

  const toggleMic = useCallback(
    (mode: "once" | "wake" | "live") => {
      const ctor =
        (window as unknown as { SpeechRecognition?: new () => SpeechRecLike; webkitSpeechRecognition?: new () => SpeechRecLike }).SpeechRecognition ??
        (window as unknown as { webkitSpeechRecognition?: new () => SpeechRecLike }).webkitSpeechRecognition;
      if (!ctor) {
        setTurns((prev) => [...prev.slice(-39), { id: `v-${Date.now()}`, role: "sprite", text: "Mic unavailable in this window.", model: "voice" }]);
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
          void sendCommand(finalUtter);
        }, 1200);
      };
      rec.onerror = (ev) => {
        if (ev.error !== "no-speech" && ev.error !== "aborted") pushAudit("voice_error", "IDLE", `Mic error: ${ev.error}`);
      };
      rec.onend = () => {
        setListening(false);
        if (mode === "once") setOrbState("IDLE");
      };
      recRef.current = rec;
      setWakeOn(mode === "wake");
      setLiveTalk(mode === "live");
      setListening(true);
      setOrbState("LISTENING");
      rec.start();
    },
    [lang, listening, liveTalk, wakeOn, sendCommand, pushAudit, stopSpeaking],
  );

  startListenRef.current = () => {
    if (!liveTalkRef.current || listening || inFlightRef.current || speakingRef.current) return;
    toggleMic("live");
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        stopSpeaking();
        setDrawerOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [stopSpeaking]);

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
        setTurns((prev) => [
          ...prev.slice(-39),
          { id: `cv-${Date.now()}`, role: "sprite", text: String(data.message || (next ? "OpenCV camera opened." : "OpenCV camera closed.")), model: "opencv-cpu" },
        ]);
      } else {
        setTurns((prev) => [
          ...prev.slice(-39),
          { id: `cv-${Date.now()}`, role: "sprite", text: `OpenCV error: ${String(data.error || "failed")}`, model: "opencv-cpu" },
        ]);
      }
    } catch (err) {
      setTurns((prev) => [...prev.slice(-39), { id: `cv-${Date.now()}`, role: "sprite", text: `OpenCV request failed: ${String(err)}`, model: "error" }]);
    }
  }, [opencvOn]);

  const toggleDuplex = useCallback(() => {
    if (duplexState === "live" || duplexState === "connecting") {
      duplexClientRef.current?.stop();
      setDuplexState("idle");
      setOrbState("IDLE");
      setSpeaking(false);
      return;
    }
    if (!connected) {
      setTurns((prev) => [...prev.slice(-39), { id: `dxo-${Date.now()}`, role: "sprite", text: "Core API is offline on port 8000 — start SpriteAssistant first.", model: "offline" }]);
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
          setOrbState("LISTENING");
        } else if (st === "connecting") {
          duplexActiveRef.current = true;
          setDuplexState("connecting");
          setOrbState("THINKING");
        } else if (st === "error") {
          duplexActiveRef.current = false;
          setDuplexState("error");
          setOrbState("IDLE");
          setTurns((prev) => [...prev.slice(-39), { id: `dx-${Date.now()}`, role: "sprite", text: detail ?? "Realtime voice error.", model: duplexProvider }]);
        } else {
          duplexActiveRef.current = false;
          setDuplexState("idle");
          setOrbState("IDLE");
        }
      },
      onSpeaking: (active) => {
        setSpeaking(active);
        setOrbState(active ? "SPEAKING" : "LISTENING");
      },
      onTranscript: (role, text) => {
        if (!text.trim()) return;
        setTurns((prev) => {
          const tail = prev[prev.length - 1];
          if (tail && tail.role === role && tail.model === `${duplexProvider}-live`) {
            const merged = text.startsWith(tail.text) ? text : `${tail.text}${text}`;
            return [...prev.slice(0, -1), { ...tail, text: merged }];
          }
          return [...prev.slice(-39), { id: `dxt-${Date.now()}`, role, text, model: `${duplexProvider}-live` }];
        });
      },
      onTheme: (nextTheme) => setTheme(nextTheme),
      onVoiceChange: (preset) => {
        if (VOICE_PRESETS.some((v) => v.id === preset)) setVoicePreset(preset);
      },
    });
  }, [connected, duplexProvider, duplexState, stopSpeaking]);

  const handleKill = async () => {
    setKilled(true);
    setOrbState("IDLE");
    setProposal(null);
    duplexClientRef.current?.stop();
    setDuplexState("idle");
    recRef.current?.stop();
    stopSpeaking();
    setLiveTalk(false);
    setListening(false);
    setWakeOn(false);
    if (tokenRef.current) {
      await fetch("/api/v1/kill", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
        body: JSON.stringify({ reason: "ui_emergency_stop" }),
      }).catch(() => {});
    }
    pushAudit("kill_switch", "IDLE", "Emergency stop engaged");
  };

  const handleReset = async () => {
    setKilled(false);
    if (tokenRef.current) {
      await fetch("/api/v1/resume", { method: "POST", headers: { Authorization: `Bearer ${tokenRef.current}` } }).catch(() => {});
    }
    pushAudit("session_resumed", "IDLE", "Core resumed");
  };

  const updateRuntimeSetting = async (patch: {
    active_model?: string;
    routing_mode?: "hybrid" | "offline";
    repo_mode?: RepoUsageMode;
    max_active_skills?: number;
    num_ctx?: number;
    pinned_repos?: string[];
    voice_preset?: string;
  }) => {
    if (patch.active_model) setActiveModel(patch.active_model);
    if (patch.routing_mode) setRoutingMode(patch.routing_mode);
    if (patch.repo_mode) setRepoMode(patch.repo_mode);
    if (typeof patch.max_active_skills === "number") setMaxActiveSkills(patch.max_active_skills);
    if (typeof patch.num_ctx === "number") setNumCtx(patch.num_ctx);
    if (patch.pinned_repos) setPinnedRepos(patch.pinned_repos);
    if (patch.voice_preset) setVoicePreset(patch.voice_preset);
    if (!tokenRef.current) return;
    await fetch("/api/v1/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
      body: JSON.stringify(patch),
    }).catch(() => {});
  };

  const handleTogglePin = async (repoName: string, pinned: boolean) => {
    if (!tokenRef.current) return;
    const res = await fetch("/api/v1/repos/pin", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
      body: JSON.stringify({ repo: repoName, pinned }),
    }).catch(() => null);
    if (res && res.ok) {
      const d = await safeParseJson(res);
      if (Array.isArray(d.pinned_repos)) setPinnedRepos(d.pinned_repos.map((p: unknown) => String(p)));
    }
  };

  const handleApprove = async (proposalId: string) => {
    if (!proposal || !tokenRef.current) return;
    const hash = await sha256Hex(canonicalJson(proposal.args));
    const res = await fetch("/api/v1/approve", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
      body: JSON.stringify({
        proposal_id: proposalId,
        token: {
          proposal_id: proposalId,
          args_sha256: hash,
          approver_channel: "ui",
          voiceprint_verified: false,
          expires_at: new Date(Date.now() + 30_000).toISOString(),
        },
      }),
    });
    const out = await safeParseJson(res);
    setProposal(null);
    setTurns((prev) => [...prev.slice(-39), { id: `ap-${Date.now()}`, role: "sprite", text: `Action result: ${JSON.stringify(out)}`, tool: "hitl_approved" }]);
    pushAudit("approval_granted", "IDLE", `Approved ${proposalId}`);
  };

  const handleReject = async (proposalId: string) => {
    if (tokenRef.current) {
      await fetch("/api/v1/reject", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
        body: JSON.stringify({ proposal_id: proposalId }),
      }).catch(() => {});
    }
    setProposal(null);
    pushAudit("approval_rejected", "IDLE", `Rejected ${proposalId}`);
  };

  const handleIngestRepo = async (url: string) => {
    if (!tokenRef.current) return;
    setRepoBusy(true);
    setRepoMsg("Cloning & indexing safely...");
    try {
      const res = await fetch("/api/v1/repos/ingest", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
        body: JSON.stringify({ url }),
      });
      const d = await safeParseJson(res);
      const repoObj = d.repo as { owner?: string; repo?: string; license?: string } | undefined;
      setRepoMsg(d.ok && repoObj ? `Indexed ${repoObj.owner}/${repoObj.repo} (${repoObj.license})` : String(d.error ?? d.detail ?? "Failed"));
      void refreshPanels();
    } catch (err) {
      setRepoMsg(`Error: ${String(err)}`);
    } finally {
      setRepoBusy(false);
    }
  };

  const handleUpdateAllRepos = async () => {
    if (!tokenRef.current) return;
    setRepoBusy(true);
    setRepoMsg("Updating ingested repos...");
    try {
      const res = await fetch("/api/v1/repos/update-all", { method: "POST", headers: { Authorization: `Bearer ${tokenRef.current}` } });
      const d = await safeParseJson(res);
      setRepoMsg(`Updated ${String(d.updated ?? 0)}/${String(d.total ?? 0)} repo(s).`);
      void refreshPanels();
    } finally {
      setRepoBusy(false);
    }
  };

  const handleToggleEngine = async (repo: string, enabled: boolean) => {
    if (!tokenRef.current) return;
    const res = await fetch("/api/v1/engines/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
      body: JSON.stringify({ repo, enabled }),
    }).catch(() => null);
    if (res) {
      const d = await safeParseJson(res);
      setEngineMsg(d.ok ? `${String(d.repo)}: ${d.enabled ? "ON" : "OFF"} (${String(d.status)})` : String(d.error ?? "Blocked"));
      void refreshPanels();
    }
  };

  const handleProbeEngine = async (repo: string) => {
    if (!tokenRef.current) return;
    setEngineMsg(`Testing ${repo}...`);
    const res = await fetch("/api/v1/engines/probe", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
      body: JSON.stringify({ repo }),
    }).catch(() => null);
    if (res) {
      const d = await safeParseJson(res);
      setEngineMsg(`${String(d.repo)} [${String(d.status)}] · files=${String(d.files_on_disk ?? "?")} · ${JSON.stringify(d.live_check ?? {})}`);
    }
  };

  const handleSearchEngineFiles = async (repo: string, query: string) => {
    if (!tokenRef.current) return;
    setEngineMsg(`Searching ${repo} for "${query}"...`);
    const res = await fetch("/api/v1/engines/search", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
      body: JSON.stringify({ repo, query, max_hits: 5 }),
    }).catch(() => null);
    if (res) {
      const d = await safeParseJson(res);
      const hits = Array.isArray(d.hits) ? (d.hits as Array<{ file: string; snippet: string }>) : [];
      setEngineMsg(hits.length === 0 ? `No matches for "${query}" in ${repo}.` : hits.map((h) => `${h.file}: ${h.snippet.slice(0, 95)}`).join("\n"));
    }
  };

  const handleSelfDevDraft = async (path: string, goal: string) => {
    if (!tokenRef.current) return;
    setSelfDevBusy(true);
    setSelfDevMsg(`Reading ${path} and drafting patch...`);
    try {
      const res = await fetch("/api/v1/self-dev/draft", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
        body: JSON.stringify({ path, goal }),
      });
      const d = await safeParseJson(res);
      if (d.ok && d.draft) {
        const draft = d.draft as SelfDevDraft;
        setSelfDevDraft(draft);
        setSelfDevMsg(`Draft ready for ${draft.path}. Review the diff and click Approve & Verify.`);
      } else {
        setSelfDevMsg(`Could not draft patch: ${String(d.error ?? d.detail ?? "unknown error")}`);
      }
    } catch (err) {
      setSelfDevMsg(`Draft error: ${String(err)}`);
    } finally {
      setSelfDevBusy(false);
    }
  };

  const handleSelfDevApply = async (draftId: string) => {
    if (!tokenRef.current) return;
    setSelfDevBusy(true);
    setSelfDevMsg("Backing up, applying patch, and verifying...");
    try {
      const res = await fetch("/api/v1/self-dev/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
        body: JSON.stringify({ draft_id: draftId, approved: true, run_verify: true }),
      });
      const d = await safeParseJson(res);
      setSelfDevDraft(null);
      if (d.ok) {
        const rec = d.record as { path?: string } | undefined;
        setSelfDevMsg(`Applied & verified ${rec?.path ?? ""}!`);
      } else if (d.rolled_back) {
        const checks = ((d.verify as { checks?: Array<{ ok: boolean; cmd: string; output: string }> } | undefined)?.checks) ?? [];
        const failed = checks.find((c) => !c.ok);
        setSelfDevMsg(`Verification failed — auto-rolled back. ${failed ? `${failed.cmd}: ${String(failed.output).slice(0, 240)}` : ""}`);
      } else {
        setSelfDevMsg(`Apply error: ${String(d.error ?? d.detail ?? "unknown")}`);
      }
      void refreshPanels();
    } finally {
      setSelfDevBusy(false);
    }
  };

  const handleSelfDevRollback = async (draftId: string) => {
    if (!tokenRef.current) return;
    setSelfDevBusy(true);
    try {
      const res = await fetch("/api/v1/self-dev/rollback", {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
        body: JSON.stringify({ draft_id: draftId }),
      });
      const d = await safeParseJson(res);
      setSelfDevMsg(d.ok ? `Restored backup of ${String(d.restored ?? "")}.` : `Rollback error: ${String(d.error ?? "failed")}`);
      void refreshPanels();
    } finally {
      setSelfDevBusy(false);
    }
  };

  const handleSaveKey = async (keyName: string, value: string) => {
    if (!tokenRef.current) return;
    await fetch("/api/v1/keys", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${tokenRef.current}` },
      body: JSON.stringify({ key_name: keyName, value }),
    }).catch(() => {});
    pushAudit("vault_updated", "IDLE", `Updated ${keyName}`);
    void connectCore();
  };

  const handleDeleteKey = async (keyName: string) => {
    if (!tokenRef.current) return;
    await fetch(`/api/v1/keys/${encodeURIComponent(keyName)}`, {
      method: "DELETE",
      headers: { Authorization: `Bearer ${tokenRef.current}` },
    }).catch(() => {});
    pushAudit("vault_cleared", "IDLE", `Cleared ${keyName}`);
    void connectCore();
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void sendCommand(input);
  };

  const openDrawer = (tab: DrawerTab) => {
    setRightTab(tab);
    setDrawerOpen(true);
  };

  const vramPct = Math.min(100, Math.round(((telemetry.vram_used_mb ?? 0) / (telemetry.vram_total_mb ?? 6144)) * 100));
  const ramPct = Math.min(100, Math.round(telemetry.ram_used_pct ?? 0));
  const timeStr = clock.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const dateStr = clock.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" }).toUpperCase();
  const orbSubtitle =
    duplexState === "live"
      ? `${duplexProvider.toUpperCase()} DUPLEX · NATURAL VOICE LIVE`
      : duplexState === "connecting"
        ? "CONNECTING REAL-TIME VOICE..."
        : !connected
          ? "CORE API OFFLINE · RESTART SPRITEASSISTANT"
          : listening
            ? 'LISTENING LIVE · SPEAK FREELY'
            : undefined;

  return (
    <div className="web-grid relative flex h-screen flex-col overflow-hidden text-slate-100" data-theme={theme}>
      {/* Minimal Cinematic Top Bar */}
      <header className="relative z-20 flex items-center justify-between px-6 py-4">
        <div>
          <h1 className="text-lg font-black tracking-[0.42em] text-rose-400">S·P·R·I·T·E</h1>
          <p className="mt-0.5 text-[10px] uppercase tracking-[0.2em] text-rose-200/60">
            Neural Interface · {ollamaOk ? activeModel : "Ollama standby"} ·{" "}
            {realtimeReady.gemini ? "Duplex Ready" : "Local Voice"}
          </p>
        </div>

        <div className="flex items-center gap-3">
          <span
            className={`rounded-full border px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-[0.18em] ${
              connected
                ? online
                  ? "border-sky-400/40 bg-sky-500/10 text-sky-300"
                  : "border-emerald-400/40 bg-emerald-500/10 text-emerald-300"
                : "border-amber-400/50 bg-amber-500/15 text-amber-300"
            }`}
          >
            {connected ? routingMode : "OFFLINE"}
          </span>
          <div className="hidden text-right sm:block">
            <div className="text-base font-bold leading-none tracking-wider text-slate-100">{timeStr}</div>
            <div className="mt-0.5 text-[9px] tracking-[0.18em] text-rose-200/60">{dateStr}</div>
          </div>
          <button
            type="button"
            aria-label="Open Control Drawer"
            onClick={() => setDrawerOpen((v) => !v)}
            className="glass-pill rounded-full px-3 py-1.5 text-[11px] font-semibold text-rose-100 hover:border-rose-400"
          >
            {drawerOpen ? "Close" : "Controls"}
          </button>
          <KillSwitchBar killed={killed} onKill={() => void handleKill()} onReset={() => void handleReset()} />
        </div>
      </header>

      {/* Auto-Reconnect Banner when Core API is down */}
      {!connected && (
        <div className="relative z-20 mx-auto flex items-center gap-3 rounded-full border border-amber-400/50 bg-amber-950/75 px-4 py-1.5 text-[11px] text-amber-200 backdrop-blur-md">
          <span>Sprite Core API isn&apos;t answering on port 8000 — start SpriteAssistant from your Desktop shortcut.</span>
          <button type="button" onClick={() => void connectCore()} className="rounded-full bg-amber-400 px-2.5 py-0.5 text-[10px] font-bold text-slate-950">
            Retry
          </button>
        </div>
      )}

      {/* Center Atmospheric Stage with Huge Orb + Minimal Floating Glass Cards */}
      <main className="relative flex flex-1 items-center justify-center px-6">
        {/* Left Floating Card: Transcript */}
        <aside className="hud-card absolute left-6 top-6 z-10 hidden w-72 flex-col p-4 lg:flex">
          <button
            type="button"
            onClick={() => setShowTranscript((v) => !v)}
            className="flex items-center justify-between text-[10px] font-bold uppercase tracking-[0.24em] text-rose-300"
          >
            <span>Transcript</span>
            <span>{showTranscript ? "▾" : "▸"}</span>
          </button>
          {showTranscript && (
            <div ref={feedRef} className="mt-3 max-h-64 space-y-2.5 overflow-y-auto pr-1 text-xs">
              {turns.slice(-12).map((t) => (
                <div key={t.id}>
                  <div className={`text-[9px] font-bold uppercase tracking-[0.2em] ${t.role === "user" ? "text-sky-300" : "text-rose-400"}`}>
                    {t.role === "user" ? "You" : "Sprite"}
                    {t.model ? <span className="ml-1.5 font-normal text-slate-500">{t.model}</span> : null}
                  </div>
                  <p className="mt-0.5 break-words leading-relaxed text-slate-200/95">{t.text}</p>
                </div>
              ))}
            </div>
          )}
        </aside>

        {/* Center Hero Orb */}
        <OrbCanvas state={orbState} activity={activity} subtitle={orbSubtitle} />

        {/* Right Floating Card: System Vitals */}
        <aside className="hud-card absolute right-6 top-6 z-10 hidden w-72 flex-col p-4 lg:flex">
          <button
            type="button"
            onClick={() => setShowSystem((v) => !v)}
            className="flex items-center justify-between text-[10px] font-bold uppercase tracking-[0.24em] text-rose-300"
          >
            <span>System</span>
            <span>{showSystem ? "▾" : "▸"}</span>
          </button>
          {showSystem && (
            <div className="mt-3 space-y-2.5 text-[11px]">
              <div>
                <div className="flex justify-between text-[10px] text-slate-300">
                  <span>VRAM</span>
                  <span>{telemetry.vram_used_mb ?? 0} / {telemetry.vram_total_mb ?? 6144} MB</span>
                </div>
                <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-800/90">
                  <div className="h-full rounded-full bg-rose-500" style={{ width: `${vramPct}%` }} />
                </div>
              </div>
              <div>
                <div className="flex justify-between text-[10px] text-slate-300">
                  <span>RAM</span>
                  <span>{ramPct}% ({telemetry.ram_avail_gb ?? 0} GB free)</span>
                </div>
                <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-800/90">
                  <div className="h-full rounded-full bg-amber-400" style={{ width: `${ramPct}%` }} />
                </div>
              </div>
              <div className="space-y-1.5 border-t border-rose-500/15 pt-2 text-[10px]">
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">MODEL</span>
                  <select
                    aria-label="Active Model"
                    value={activeModel}
                    onChange={(e) => void updateRuntimeSetting({ active_model: e.target.value })}
                    className="rounded border border-rose-500/25 bg-slate-950/70 px-1.5 py-0.5 text-[10px] text-slate-100"
                  >
                    {availableModels.map((m) => (
                      <option key={m} value={m}>
                        {m === "auto"
                          ? "Auto (All Keys + GPU)"
                          : m === "cloud:gemini"
                            ? "Cloud · Gemini Flash"
                            : m === "cloud:nvidia_nim"
                              ? "Cloud · NVIDIA Nemotron"
                              : m === "cloud:openai"
                                ? "Cloud · OpenAI"
                                : m === "cloud:openrouter"
                                  ? "Cloud · OpenRouter"
                                  : m}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-400">VOICE</span>
                  <select
                    aria-label="Voice Persona"
                    value={voicePreset}
                    onChange={(e) => void updateRuntimeSetting({ voice_preset: e.target.value })}
                    className="max-w-[155px] rounded border border-rose-500/25 bg-slate-950/70 px-1.5 py-0.5 text-[10px] text-slate-100"
                  >
                    {VOICE_PRESETS.map((v) => (
                      <option key={v.id} value={v.id}>{v.label}</option>
                    ))}
                  </select>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">ENGINES</span>
                  <button type="button" onClick={() => openDrawer("engines")} className="text-rose-300 hover:underline">
                    {engineSummary?.live_ready ?? 0}/{engines.length} live ↗
                  </button>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">REPOS</span>
                  <button type="button" onClick={() => openDrawer("repos")} className="text-rose-300 hover:underline">
                    {repos.length} ({repoMode}) ↗
                  </button>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">SELF-DEV</span>
                  <button type="button" onClick={() => openDrawer("selfdev")} className="text-rose-300 hover:underline">
                    Open Editor ↗
                  </button>
                </div>
              </div>
            </div>
          )}
        </aside>

        {/* Compact mobile transcript strip */}
        {turns.length > 0 && (
          <div className="pointer-events-none absolute bottom-4 left-4 right-4 text-center text-xs text-slate-200/90 lg:hidden">
            {turns[turns.length - 1].text}
          </div>
        )}
      </main>

      {/* Sleek Floating Bottom Dock */}
      <footer className="relative z-20 flex flex-col items-center gap-3 px-4 pb-6">
        <div className="flex flex-wrap items-center justify-center gap-2">
          <button
            type="button"
            onClick={toggleDuplex}
            className={`rounded-full px-4 py-1.5 text-[11px] font-bold uppercase tracking-[0.16em] transition ${
              duplexState === "live"
                ? "bg-emerald-500 text-slate-950 shadow-[0_0_24px_rgba(16,185,129,0.55)]"
                : duplexState === "connecting"
                  ? "bg-amber-400 text-slate-950"
                  : "border border-rose-400/60 bg-rose-600/85 text-white shadow-[0_0_24px_rgba(255,46,85,0.35)] hover:bg-rose-500"
            }`}
          >
            {duplexState === "live" ? "End Duplex Voice" : duplexState === "connecting" ? "Connecting..." : "Duplex Voice (Real)"}
          </button>
          <button
            type="button"
            disabled={duplexState === "live" || duplexState === "connecting"}
            onClick={() => toggleMic("live")}
            className={`glass-pill rounded-full px-3.5 py-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] disabled:opacity-35 ${
              liveTalk ? "border-sky-400 text-sky-300" : "text-slate-200 hover:border-rose-400/60"
            }`}
          >
            {liveTalk ? "Hands-Free ON" : "Hands-Free"}
          </button>
          <button
            type="button"
            disabled={duplexState === "live" || duplexState === "connecting"}
            onClick={() => toggleMic("wake")}
            className={`glass-pill rounded-full px-3.5 py-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] disabled:opacity-35 ${
              wakeOn ? "border-emerald-400 text-emerald-300" : "text-slate-200 hover:border-rose-400/60"
            }`}
          >
            {wakeOn ? "Wake: ON" : "Wake: Sprite"}
          </button>
          <button
            type="button"
            onClick={() => void toggleOpenCV()}
            className={`glass-pill rounded-full px-3.5 py-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] ${
              opencvOn ? "border-sky-400 text-sky-300 shadow-[0_0_16px_rgba(56,189,248,0.35)]" : "text-slate-200 hover:border-sky-400/60"
            }`}
          >
            {opencvOn ? "OpenCV: LIVE" : "OpenCV Gestures"}
          </button>
        </div>

        {showQuickMenu && (
          <div className="glass-pill flex flex-wrap justify-center gap-1.5 rounded-2xl px-3 py-2">
            {QUICK_ACTIONS.map((cmd) => (
              <button
                key={cmd}
                type="button"
                onClick={() => void sendCommand(cmd)}
                className="rounded-full border border-rose-500/25 bg-slate-950/60 px-3 py-1 text-[11px] text-slate-200 hover:border-rose-400 hover:text-white"
              >
                {cmd}
              </button>
            ))}
            <select
              aria-label="Realtime Duplex Provider"
              value={duplexProvider}
              onChange={(e) => setDuplexProvider(e.target.value as "gemini" | "openai")}
              className="rounded-full border border-rose-500/30 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-200"
            >
              <option value="gemini">Gemini Live</option>
              <option value="openai">OpenAI Realtime</option>
            </select>
            <select
              aria-label="Neural Voice Profile"
              value={voicePreset}
              onChange={(e) => void updateRuntimeSetting({ voice_preset: e.target.value })}
              className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-200"
            >
              {VOICE_PRESETS.map((v) => (
                <option key={v.id} value={v.id}>{v.label}</option>
              ))}
            </select>
            <select
              aria-label="Voice Language"
              value={lang}
              onChange={(e) => setLang(e.target.value)}
              className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-200"
            >
              {LANGUAGES.map((l) => (
                <option key={l.code} value={l.code}>{l.label}</option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => setTtsEnabled((v) => !v)}
              className="rounded-full border border-slate-700 px-2.5 py-1 text-[11px] text-slate-200"
            >
              TTS: {ttsEnabled ? "ON" : "OFF"}
            </button>
          </div>
        )}

        <form onSubmit={handleSubmit} className="glass-pill flex w-full max-w-xl items-center gap-2 rounded-2xl p-1.5">
          <button
            type="button"
            aria-label="Speak Once"
            onClick={() => toggleMic("once")}
            className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-sm font-bold transition ${
              listening ? "bg-sky-400 text-slate-950" : "bg-rose-600/85 text-white hover:bg-rose-500"
            }`}
          >
            {listening ? "●" : "🎙"}
          </button>
          <button
            type="button"
            aria-label="Quick Actions"
            onClick={() => setShowQuickMenu((v) => !v)}
            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-rose-500/20 text-slate-300 hover:border-rose-400 hover:text-white"
          >
            ⊞
          </button>
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            disabled={killed || busy}
            placeholder="Ask Sprite anything..."
            className="min-w-0 flex-1 bg-transparent px-2 text-sm text-slate-100 placeholder-rose-200/40 focus:outline-none"
          />
          <button
            type="submit"
            disabled={killed || busy || !input.trim()}
            className="flex h-9 w-10 shrink-0 items-center justify-center rounded-xl bg-rose-600 text-sm font-bold text-white hover:bg-rose-500 disabled:opacity-35"
          >
            {busy ? "…" : "➤"}
          </button>
        </form>
      </footer>

      {/* Slide-Over Glass Drawer for Power Panels (Hidden by Default!) */}
      {drawerOpen && (
        <div className="fixed inset-0 z-40 flex justify-end bg-black/45 backdrop-blur-sm" onClick={() => setDrawerOpen(false)}>
          <div
            className="flex h-full w-full max-w-md flex-col gap-3 overflow-y-auto border-l border-rose-500/30 bg-[#0b0409]/92 p-4 backdrop-blur-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <span className="text-xs font-bold uppercase tracking-[0.26em] text-rose-300">Sprite Control Drawer</span>
              <button
                type="button"
                onClick={() => setDrawerOpen(false)}
                className="rounded-lg border border-slate-700 px-2 py-0.5 text-xs text-slate-300 hover:border-rose-400"
              >
                ✕
              </button>
            </div>
            <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Inspector Tabs">
              {(
                [
                  ["engines", `Engines (${engineSummary?.live_ready ?? 0}/${engines.length})`],
                  ["selfdev", "Self-Dev"],
                  ["skills", `Skills (${skills.length})`],
                  ["memory", `Memory (${facts.length})`],
                  ["repos", `Repos (${repos.length})`],
                  ["keys", "Keys & UI"],
                  ["audit", `Audit (${audit.length})`],
                ] as const
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  aria-selected={rightTab === id}
                  onClick={() => setRightTab(id)}
                  className={`rounded-lg px-2.5 py-1 text-[11px] font-semibold transition ${
                    rightTab === id ? "bg-rose-600 text-white" : "border border-slate-800 bg-slate-950/60 text-slate-300 hover:border-rose-400/50"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
            {rightTab === "engines" && (
              <RepoEnginesPanel
                engines={engines}
                summary={engineSummary}
                statusMsg={engineMsg}
                onToggle={(r, en) => void handleToggleEngine(r, en)}
                onProbe={(r) => void handleProbeEngine(r)}
                onSearchFiles={(r, q) => void handleSearchEngineFiles(r, q)}
              />
            )}
            {rightTab === "selfdev" && (
              <SelfDevPanel
                files={selfDevFiles}
                pendingDraft={selfDevDraft}
                history={selfDevHistory}
                busy={selfDevBusy}
                statusMsg={selfDevMsg}
                onDraft={(p, g) => void handleSelfDevDraft(p, g)}
                onApply={(id) => void handleSelfDevApply(id)}
                onDiscard={() => setSelfDevDraft(null)}
                onRollback={(id) => void handleSelfDevRollback(id)}
              />
            )}
            {rightTab === "skills" && <SkillDrawer skills={skills} />}
            {rightTab === "memory" && <MemoryInspector facts={facts} />}
            {rightTab === "repos" && (
              <RepoUpdatePanel
                repos={repos}
                busy={repoBusy}
                statusMsg={repoMsg}
                repoMode={repoMode}
                maxActiveSkills={maxActiveSkills}
                numCtx={numCtx}
                pinnedRepos={pinnedRepos}
                onIngest={(u) => void handleIngestRepo(u)}
                onUpdateAll={() => void handleUpdateAllRepos()}
                onChangeMode={(m) => void updateRuntimeSetting({ repo_mode: m })}
                onChangeMaxSkills={(n) => void updateRuntimeSetting({ max_active_skills: n })}
                onChangeNumCtx={(ctx) => void updateRuntimeSetting({ num_ctx: ctx })}
                onTogglePin={(name, pin) => void handleTogglePin(name, pin)}
              />
            )}
            {rightTab === "keys" && (
              <KeysThemePanel
                keys={apiKeys}
                theme={theme}
                onThemeChange={setTheme}
                onSaveKey={(n, v) => void handleSaveKey(n, v)}
                onDeleteKey={(n) => void handleDeleteKey(n)}
              />
            )}
            {rightTab === "audit" && <AuditTimeline entries={audit} />}
          </div>
        </div>
      )}

      <ApprovalModal
        proposal={proposal}
        onApprove={(id) => void handleApprove(id)}
        onReject={(id) => void handleReject(id)}
      />
    </div>
  );
}
