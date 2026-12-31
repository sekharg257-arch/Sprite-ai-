import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { BotsJobsRail } from "./components/BotsJobsRail";
import { ControlDrawer, type DrawerTab, buildDrawerProps } from "./components/ControlDrawer";
import { GlassFrame } from "./components/GlassFrame";
import { ApprovalModal } from "./hitl/ApprovalModal";
import { KillSwitchBar } from "./hitl/KillSwitchBar";
import { VOICE_PRESETS, safeParseJson, useCoreConnection } from "./hooks/useCoreConnection";
import { useVoiceControls } from "./hooks/useVoiceControls";
import { OrbCanvas } from "./orb/OrbCanvas";
import type { ChatTurn } from "./types";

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

export const MODEL_LABELS: Record<string, string> = {
  auto: "Auto (All Keys + GPU)",
  "cloud:cloudflare": "Cloud · Cloudflare AI (Off-Laptop)",
  "cloud:gemini": "Cloud · Gemini Flash",
  "cloud:nvidia_nim": "Cloud · NVIDIA Nemotron",
  "cloud:openai": "Cloud · OpenAI",
  "cloud:openrouter": "Cloud · OpenRouter",
};

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException
    ? err.name === "AbortError"
    : typeof err === "object" && err !== null && (err as { name?: string }).name === "AbortError";
}

export function App() {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [rightTab, setRightTab] = useState<DrawerTab>("engines");
  const [selectedBotId, setSelectedBotId] = useState<string | null>(null);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [showTranscript, setShowTranscript] = useState(true);
  const [showSystem, setShowSystem] = useState(true);
  const [showQuickMenu, setShowQuickMenu] = useState(false);
  const [clock, setClock] = useState(() => new Date());
  const [turns, setTurns] = useState<ChatTurn[]>([
    { id: "welcome", role: "sprite", text: "Tap Duplex Voice for real-time natural conversation, or type below.", model: "core" },
  ]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);

  const feedRef = useRef<HTMLDivElement | null>(null);
  const inFlightRef = useRef(false);
  const chatAbortRef = useRef<AbortController | null>(null);
  const lastSentRef = useRef<{ text: string; ts: number }>({ text: "", ts: 0 });
  const sendCommandRef = useRef<(rawText: string) => void>(() => {});

  const appendTurn = useCallback((turn: ChatTurn) => {
    setTurns((prev) => [...prev.slice(-39), turn]);
  }, []);

  const mergeDuplexTranscript = useCallback((role: "user" | "sprite", text: string, provider: "gemini" | "openai") => {
    setTurns((prev) => {
      const tail = prev[prev.length - 1];
      if (tail && tail.role === role && tail.model === `${provider}-live`) {
        const merged = text.startsWith(tail.text) ? text : `${tail.text}${text}`;
        return [...prev.slice(0, -1), { ...tail, text: merged }];
      }
      return [...prev.slice(-39), { id: `dxt-${Date.now()}`, role, text, model: `${provider}-live` }];
    });
  }, []);

  const core = useCoreConnection(appendTurn);

  const interruptChat = useCallback(() => {
    if (chatAbortRef.current) {
      chatAbortRef.current.abort();
      chatAbortRef.current = null;
    }
    inFlightRef.current = false;
    setBusy(false);
    core.setOrbState("IDLE");
  }, [core.setOrbState]);

  const onTranscriptCommand = useCallback((text: string) => sendCommandRef.current(text), []);
  const voice = useVoiceControls({
    connected: core.connected,
    voicePreset: core.voicePreset,
    tokenRef: core.tokenRef,
    inFlightRef,
    onSetOrbState: core.setOrbState,
    onSetTheme: core.setTheme,
    onSetVoicePreset: core.setVoicePreset,
    onTranscriptCommand,
    onInterruptChat: interruptChat,
    appendTurn,
    mergeDuplexTranscript,
    pushAudit: core.pushAudit,
  });

  useEffect(() => {
    const t = window.setInterval(() => setClock(new Date()), 30_000);
    return () => window.clearInterval(t);
  }, []);

  useEffect(() => {
    feedRef.current?.scrollTo?.({ top: feedRef.current.scrollHeight, behavior: "smooth" });
  }, [turns]);

  useEffect(() => {
    const syncFs = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", syncFs);
    syncFs();
    return () => document.removeEventListener("fullscreenchange", syncFs);
  }, []);

  const toggleFullscreen = useCallback(async () => {
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen?.();
      } else {
        await document.documentElement.requestFullscreen?.();
      }
    } catch (err) {
      console.warn("Fullscreen toggle unavailable:", err);
    }
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        voice.interruptAll();
        setDrawerOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [voice.interruptAll]);

  const sendCommand = useCallback(
    async (rawText: string) => {
      const text = rawText.trim();
      if (!text || inFlightRef.current) return;
      const now = Date.now();
      if (text.toLowerCase() === lastSentRef.current.text && now - lastSentRef.current.ts < 3500) return;
      lastSentRef.current = { text: text.toLowerCase(), ts: now };
      inFlightRef.current = true;
      setShowQuickMenu(false);
      appendTurn({ id: `u-${now}`, role: "user", text });
      setInput("");
      setBusy(true);
      core.setOrbState("THINKING");

      const controller = new AbortController();
      chatAbortRef.current = controller;
      try {
        const tok = await core.ensureToken();
        const res = await fetch("/api/v1/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json", ...(tok ? { Authorization: `Bearer ${tok}` } : {}) },
          body: JSON.stringify({ prompt: text, adapter: "ollama" }),
          signal: controller.signal,
        });
        const data = await safeParseJson(res);
        if (controller.signal.aborted) return;
        const replyText = String(data.reply ?? data.error ?? data.detail ?? "No reply received.");
        appendTurn({
          id: `s-${Date.now()}`,
          role: "sprite",
          text: replyText,
          tool: (data.tool as string | null) ?? null,
          model: String(data.model ?? core.activeModel),
        });
        if (data.pending_proposal) core.setProposal(data.pending_proposal as Parameters<typeof core.setProposal>[0]);
        const vc = data.voice_change as { preset?: string } | undefined;
        if (vc?.preset && VOICE_PRESETS.some((v) => v.id === vc.preset)) core.setVoicePreset(vc.preset);
        if (data.theme_change === "spiderman" || data.theme_change === "stark" || data.theme_change === "obsidian") {
          core.setTheme(data.theme_change);
        }
        voice.speak(replyText);
        void core.refreshPanels();
      } catch (err) {
        if (isAbortError(err)) {
          appendTurn({ id: `stop-${Date.now()}`, role: "sprite", text: "Stopped.", model: "interrupt" });
          return;
        }
        core.setConnected(false);
        appendTurn({
          id: `e-${Date.now()}`,
          role: "sprite",
          text: "Core API is offline on port 8000. Double-click SpriteAssistant on your Desktop to restart it.",
          model: "offline",
        });
      } finally {
        if (chatAbortRef.current === controller) chatAbortRef.current = null;
        inFlightRef.current = false;
        setBusy(false);
        if (!voice.speakingRef.current) core.setOrbState("IDLE");
      }
    },
    [appendTurn, core, voice],
  );

  sendCommandRef.current = (rawText: string) => void sendCommand(rawText);

  const handleKill = () => {
    voice.interruptAll();
    voice.stopAllVoice();
    void core.killCore();
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void sendCommand(input);
  };

  const openDrawer = (tab: DrawerTab) => {
    setRightTab(tab);
    setDrawerOpen(true);
  };

  const handleSelectBot = (botId: string) => {
    setSelectedBotId(botId);
    openDrawer("bots");
  };

  const vramPct = Math.min(100, Math.round(((core.telemetry.vram_used_mb ?? 0) / (core.telemetry.vram_total_mb ?? 6144)) * 100));
  const ramPct = Math.min(100, Math.round(core.telemetry.ram_used_pct ?? 0));
  const timeStr = clock.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const dateStr = clock.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" }).toUpperCase();
  const duplexBusy = voice.duplexState === "live" || voice.duplexState === "connecting";
  const canInterrupt = busy || voice.speaking || core.orbState === "SPEAKING" || core.orbState === "THINKING";
  const isCloudModel = core.activeModel.startsWith("cloud:");
  const orbSubtitle =
    voice.duplexState === "live"
      ? `${voice.duplexProvider.toUpperCase()} DUPLEX · NATURAL VOICE LIVE`
      : voice.duplexState === "connecting"
        ? "CONNECTING REAL-TIME VOICE..."
        : !core.connected
          ? "CORE API OFFLINE · RESTART SPRITEASSISTANT"
          : voice.listening
            ? "LISTENING LIVE · SPEAK FREELY"
            : undefined;
  const selfHealBreakers = core.selfHealStatus?.active_circuit_breakers ?? 0;
  const zt = core.winAiStatus;
  const zeroTrustLabel = !zt?.available ? "OFF" : zt.killed ? "KILLED" : `e${zt.kill_epoch} · ${zt.audit_chain_valid ? "OK" : "TAMPER"}`;
  const zeroTrustTone = zt?.available && (zt.killed || !zt.audit_chain_valid) ? "text-rose-300" : "hud-accent-text";

  return (
    <GlassFrame theme={core.theme} isFullscreen={isFullscreen}>
      <header className="relative z-20 flex items-center justify-between px-5 py-3">
        <div>
          <h1 className="hud-accent-text text-lg font-black tracking-[0.42em]">S·P·R·I·T·E</h1>
          <p className="mt-0.5 text-[10px] uppercase tracking-[0.2em] text-slate-300/70">
            Neural Interface · {core.ollamaOk ? core.activeModel : "Ollama standby"} · {core.realtimeReady.gemini ? "Duplex Ready" : "Local Voice"}
          </p>
        </div>
        <div className="flex items-center gap-2.5">
          {isCloudModel && (
            <span className="hidden rounded-full border border-amber-400/45 bg-amber-500/15 px-2 py-0.5 text-[9px] font-bold uppercase tracking-[0.14em] text-amber-200 md:inline-block">
              OFF-LAPTOP CLOUD
            </span>
          )}
          <span
            className={`rounded-full border px-2.5 py-0.5 text-[10px] font-bold uppercase tracking-[0.18em] ${
              core.connected
                ? core.online
                  ? "border-sky-400/40 bg-sky-500/10 text-sky-300"
                  : "border-emerald-400/40 bg-emerald-500/10 text-emerald-300"
                : "border-amber-400/50 bg-amber-500/15 text-amber-300"
            }`}
          >
            {core.connected ? core.routingMode : "OFFLINE"}
          </span>
          <div className="hidden text-right sm:block">
            <div className="text-base font-bold leading-none tracking-wider text-slate-100">{timeStr}</div>
            <div className="mt-0.5 text-[9px] tracking-[0.18em] text-slate-300/65">{dateStr}</div>
          </div>
          <button
            type="button"
            aria-label={isFullscreen ? "Exit Full-Screen" : "Enter Full-Screen"}
            title={isFullscreen ? "Exit Full-Screen (F11)" : "Enter Full-Screen (F11)"}
            onClick={() => void toggleFullscreen()}
            className="glass-pill rounded-full px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-100 hover:border-sky-400"
          >
            {isFullscreen ? "⤡ Exit" : "⤢ Full"}
          </button>
          <button type="button" aria-label="Open Control Drawer" onClick={() => setDrawerOpen((v) => !v)} className="glass-pill rounded-full px-3 py-1.5 text-[11px] font-semibold text-slate-100 hover:border-rose-400">
            {drawerOpen ? "Close" : "Controls"}
          </button>
          <KillSwitchBar killed={core.killed} onKill={handleKill} onReset={() => void core.handleReset()} />
        </div>
      </header>

      {!core.connected && (
        <div className="relative z-20 mx-auto flex items-center gap-3 rounded-full border border-amber-400/50 bg-amber-950/75 px-4 py-1 text-[11px] text-amber-200 backdrop-blur-md">
          <span>Sprite Core API isn&apos;t answering on port 8000 — start SpriteAssistant from your Desktop shortcut.</span>
          <button type="button" onClick={core.retryConnect} className="rounded-full bg-amber-400 px-2.5 py-0.5 text-[10px] font-bold text-slate-950">Retry</button>
        </div>
      )}

      <main className="relative z-10 flex min-h-0 flex-1 flex-col items-center justify-center gap-3 px-5">
        <aside className="hud-card absolute left-5 top-3 z-10 hidden w-72 flex-col p-3.5 lg:flex">
          <button type="button" onClick={() => setShowTranscript((v) => !v)} className="hud-accent-text flex items-center justify-between text-[10px] font-bold uppercase tracking-[0.24em]">
            <span>Transcript</span><span>{showTranscript ? "▾" : "▸"}</span>
          </button>
          {showTranscript && (
            <div ref={feedRef} className="mt-2.5 max-h-60 space-y-2 overflow-y-auto pr-1 text-xs">
              {turns.slice(-12).map((t) => (
                <div key={t.id}>
                  <div className={`text-[9px] font-bold uppercase tracking-[0.2em] ${t.role === "user" ? "text-sky-300" : "hud-accent-text"}`}>
                    {t.role === "user" ? "You" : "Sprite"}
                    {t.model ? <span className="ml-1.5 font-normal text-slate-500">{t.model}</span> : null}
                  </div>
                  <p className="mt-0.5 break-words leading-relaxed text-slate-200/95">{t.text}</p>
                </div>
              ))}
            </div>
          )}
        </aside>

        <OrbCanvas
          state={core.orbState}
          activity={core.activity}
          subtitle={orbSubtitle}
          theme={core.theme}
          audioLevel={voice.audioLevel}
        />

        <BotsJobsRail
          bots={core.bots}
          jobs={core.jobs}
          activeJobId={core.activeJobId}
          selectedBotId={selectedBotId}
          onSelectBot={handleSelectBot}
          onOpenJobs={() => openDrawer("jobs")}
          onCancelJob={(id) => void core.handleCancelJob(id)}
          onResumeJob={(id) => void core.handleResumeJob(id)}
        />

        <aside className="hud-card absolute right-5 top-3 z-10 hidden w-72 flex-col p-3.5 lg:flex">
          <button type="button" onClick={() => setShowSystem((v) => !v)} className="hud-accent-text flex items-center justify-between text-[10px] font-bold uppercase tracking-[0.24em]">
            <span>System</span><span>{showSystem ? "▾" : "▸"}</span>
          </button>
          {showSystem && (
            <div className="mt-2.5 space-y-2 text-[11px]">
              <div>
                <div className="flex justify-between text-[10px] text-slate-300"><span>VRAM</span><span>{core.telemetry.vram_used_mb ?? 0} / {core.telemetry.vram_total_mb ?? 6144} MB</span></div>
                <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-800/90"><div className="hud-bar-fill h-full rounded-full" style={{ width: `${vramPct}%` }} /></div>
              </div>
              <div>
                <div className="flex justify-between text-[10px] text-slate-300"><span>RAM</span><span>{ramPct}% ({core.telemetry.ram_avail_gb ?? 0} GB free)</span></div>
                <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-800/90"><div className="h-full rounded-full bg-amber-400" style={{ width: `${ramPct}%` }} /></div>
              </div>
              <div className="space-y-1.5 border-t border-white/10 pt-2 text-[10px]">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-400">MODEL</span>
                  <select aria-label="Active Model" value={core.activeModel} onChange={(e) => void core.updateRuntimeSetting({ active_model: e.target.value })} className="max-w-[165px] rounded border border-white/15 bg-slate-950/70 px-1.5 py-0.5 text-[10px] text-slate-100">
                    {core.availableModels.map((m) => <option key={m} value={m}>{MODEL_LABELS[m] ?? m}</option>)}
                  </select>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-400">VOICE</span>
                  <select aria-label="Voice Persona" value={core.voicePreset} onChange={(e) => void core.updateRuntimeSetting({ voice_preset: e.target.value })} className="max-w-[155px] rounded border border-white/15 bg-slate-950/70 px-1.5 py-0.5 text-[10px] text-slate-100">
                    {VOICE_PRESETS.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
                  </select>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">BOTS / JOBS</span>
                  <button type="button" onClick={() => openDrawer("jobs")} className="hud-accent-text hover:underline">{core.bots.length || 7} bots · {core.jobs.length} jobs ↗</button>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">ENGINES</span>
                  <button type="button" onClick={() => openDrawer("engines")} className="hud-accent-text hover:underline">{core.engineSummary?.live_ready ?? 0}/{core.engines.length} live ↗</button>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">REPOS</span>
                  <button type="button" onClick={() => openDrawer("repos")} className="hud-accent-text hover:underline">{core.repos.length} ({core.repoMode}) ↗</button>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">MEMORY</span>
                  <button type="button" onClick={() => openDrawer("memory")} className="hud-accent-text hover:underline">{core.facts.length} facts · {core.decisions.length} dec ↗</button>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">SELF-HEAL</span>
                  <button type="button" onClick={() => openDrawer("selfheal")} className="hud-accent-text hover:underline">{selfHealBreakers > 0 ? `${selfHealBreakers} breaker` : "Healthy"} ↗</button>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">SELF-DEV</span>
                  <button type="button" onClick={() => openDrawer("selfdev")} className="hud-accent-text hover:underline">Open Editor ↗</button>
                </div>
                <div className="flex items-center justify-between">
                  <span className="text-slate-400">ZERO-TRUST</span>
                  <button type="button" onClick={() => openDrawer("zerotrust")} className={`${zeroTrustTone} hover:underline`} data-testid="system-zerotrust-link">{zeroTrustLabel} ↗</button>
                </div>
              </div>
            </div>
          )}
        </aside>

        {turns.length > 0 && (
          <div className="pointer-events-none text-center text-xs text-slate-200/90 lg:hidden">
            {turns[turns.length - 1].text}
          </div>
        )}
      </main>

      <footer className="relative z-20 flex flex-col items-center gap-2.5 px-4 pb-4">
        <div className="flex flex-wrap items-center justify-center gap-2">
          <button
            type="button"
            onClick={voice.toggleDuplex}
            className={`rounded-full px-4 py-1.5 text-[11px] font-bold uppercase tracking-[0.16em] transition ${
              voice.duplexState === "live"
                ? "bg-emerald-500 text-slate-950 shadow-[0_0_24px_rgba(16,185,129,0.55)]"
                : voice.duplexState === "connecting"
                  ? "bg-amber-400 text-slate-950"
                  : "border border-rose-400/60 bg-rose-600/85 text-white shadow-[0_0_24px_rgba(255,46,85,0.35)] hover:bg-rose-500"
            }`}
          >
            {voice.duplexState === "live" ? "End Duplex Voice" : voice.duplexState === "connecting" ? "Connecting..." : "Duplex Voice (Real)"}
          </button>
          <button type="button" disabled={duplexBusy} onClick={() => voice.toggleMic("live")} className={`glass-pill rounded-full px-3.5 py-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] disabled:opacity-35 ${voice.liveTalk ? "border-sky-400 text-sky-300" : "text-slate-200 hover:border-rose-400/60"}`}>
            {voice.liveTalk ? "Hands-Free ON" : "Hands-Free"}
          </button>
          <button type="button" disabled={duplexBusy} onClick={() => voice.toggleMic("wake")} className={`glass-pill rounded-full px-3.5 py-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] disabled:opacity-35 ${voice.wakeOn ? "border-emerald-400 text-emerald-300" : "text-slate-200 hover:border-rose-400/60"}`}>
            {voice.wakeOn ? "Wake: ON" : "Wake: Sprite"}
          </button>
          <button type="button" onClick={() => void voice.toggleOpenCV()} className={`glass-pill rounded-full px-3.5 py-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] ${voice.opencvOn ? "border-sky-400 text-sky-300 shadow-[0_0_16px_rgba(56,189,248,0.35)]" : "text-slate-200 hover:border-sky-400/60"}`}>
            {voice.opencvOn ? "OpenCV: LIVE" : "OpenCV Gestures"}
          </button>
          <button
            type="button"
            onClick={() => void toggleFullscreen()}
            title="Toggle Full-Screen (F11)"
            className="glass-pill rounded-full px-3 py-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-200 hover:border-sky-400/60"
          >
            {isFullscreen ? "Exit Full (F11)" : "Full-Screen (F11)"}
          </button>
          {canInterrupt && (
            <button
              type="button"
              aria-label="Stop"
              onClick={voice.interruptAll}
              className="rounded-full border border-amber-400/70 bg-amber-500/90 px-3.5 py-1.5 text-[11px] font-black uppercase tracking-[0.14em] text-slate-950 shadow-[0_0_18px_rgba(245,158,11,0.5)] hover:bg-amber-400"
            >
              ■ Stop
            </button>
          )}
        </div>

        {showQuickMenu && (
          <div className="glass-pill flex flex-wrap justify-center gap-1.5 rounded-2xl px-3 py-2">
            {QUICK_ACTIONS.map((cmd) => (
              <button key={cmd} type="button" onClick={() => void sendCommand(cmd)} className="rounded-full border border-rose-500/25 bg-slate-950/60 px-3 py-1 text-[11px] text-slate-200 hover:border-rose-400 hover:text-white">{cmd}</button>
            ))}
            <select aria-label="Realtime Duplex Provider" value={voice.duplexProvider} onChange={(e) => voice.setDuplexProvider(e.target.value as "gemini" | "openai")} className="rounded-full border border-rose-500/30 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-200">
              <option value="gemini">Gemini Live</option><option value="openai">OpenAI Realtime</option>
            </select>
            <select aria-label="Neural Voice Profile" value={core.voicePreset} onChange={(e) => void core.updateRuntimeSetting({ voice_preset: e.target.value })} className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-200">
              {VOICE_PRESETS.map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
            </select>
            <select aria-label="Voice Language" value={voice.lang} onChange={(e) => voice.setLang(e.target.value)} className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-200">
              {LANGUAGES.map((l) => <option key={l.code} value={l.code}>{l.label}</option>)}
            </select>
            <button type="button" onClick={() => voice.setTtsEnabled((v) => !v)} className="rounded-full border border-slate-700 px-2.5 py-1 text-[11px] text-slate-200">TTS: {voice.ttsEnabled ? "ON" : "OFF"}</button>
          </div>
        )}

        <form onSubmit={handleSubmit} className="glass-pill flex w-full max-w-xl items-center gap-2 rounded-2xl p-1.5">
          <button type="button" aria-label="Speak Once" onClick={() => voice.toggleMic("once")} className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl text-sm font-bold transition ${voice.listening ? "bg-sky-400 text-slate-950" : "bg-rose-600/85 text-white hover:bg-rose-500"}`}>
            {voice.listening ? "●" : "🎙"}
          </button>
          <button type="button" aria-label="Quick Actions" onClick={() => setShowQuickMenu((v) => !v)} className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-white/15 text-slate-300 hover:border-rose-400 hover:text-white">⊞</button>
          <input type="text" value={input} onChange={(e) => setInput(e.target.value)} disabled={core.killed || busy} placeholder="Ask Sprite anything..." className="min-w-0 flex-1 bg-transparent px-2 text-sm text-slate-100 placeholder-slate-400/70 focus:outline-none" />
          <button type="submit" disabled={core.killed || busy || !input.trim()} className="flex h-9 w-10 shrink-0 items-center justify-center rounded-xl bg-rose-600 text-sm font-bold text-white hover:bg-rose-500 disabled:opacity-35">{busy ? "…" : "➤"}</button>
        </form>
      </footer>

      <ControlDrawer
        {...buildDrawerProps(core, {
          open: drawerOpen,
          activeTab: rightTab,
          onSelectTab: setRightTab,
          onClose: () => setDrawerOpen(false),
          selectedBotId,
          onSelectBot: setSelectedBotId,
        })}
      />
      <ApprovalModal proposal={core.proposal} onApprove={(id) => void core.handleApprove(id)} onReject={(id) => void core.handleReject(id)} />
    </GlassFrame>
  );
}
