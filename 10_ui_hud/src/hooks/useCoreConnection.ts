import { useCallback, useEffect, useRef, useState } from "react";
import type { ApiKeyStatus, HudTheme } from "../panels/KeysThemePanel";
import type { EngineSummary, RepoEngineItem } from "../panels/RepoEnginesPanel";
import type { IngestedRepo, RepoUsageMode } from "../panels/RepoUpdatePanel";
import type { SelfDevDraft, SelfDevRecord } from "../panels/SelfDevPanel";
import { useAgentOsData } from "./useAgentOsData";
import { useWinAiData } from "./useWinAiData";
import type {
  ActivityTag,
  AuditEntry,
  ChatTurn,
  MemoryFact,
  OrbState,
  SkillSummary,
  TelemetryData,
  ToolProposal,
} from "../types";

export const ORB_STATES: OrbState[] = ["IDLE", "LISTENING", "THINKING", "SPEAKING", "EXECUTING"];

export const VOICE_PRESETS = [
  { id: "neerja_aoede", label: "Neerja / Aoede (Female IN)", tts: "en-IN", gemini: "Aoede", openai: "coral" },
  { id: "prabhat_puck", label: "Prabhat / Puck (Male IN)", tts: "en-IN-male", gemini: "Puck", openai: "echo" },
  { id: "ryan_charon", label: "Ryan / Charon (JARVIS UK)", tts: "en-GB-jarvis", gemini: "Charon", openai: "alloy" },
  { id: "ava_kore", label: "Ava / Kore (Female US)", tts: "en-US", gemini: "Kore", openai: "sage" },
  { id: "fenrir_verse", label: "Fenrir / Verse (Bold Male)", tts: "en-GB-jarvis", gemini: "Fenrir", openai: "verse" },
];

export interface SelfHealIncident {
  kind?: string;
  action?: string;
  reason?: string;
  context?: string;
  status?: string;
  ts?: string;
  ok?: boolean;
}

export interface SelfHealStatus {
  ok?: boolean;
  auto_runtime_heal: boolean;
  auto_apply_code_patches: boolean;
  vision_diagnostics: boolean;
  vision_ready?: boolean;
  max_attempts_per_hour?: number;
  cooldown_s?: number;
  active_circuit_breakers: number;
  incidents_logged: number;
  recent?: SelfHealIncident[];
}

export interface SelfHealConfigPatch {
  auto_runtime_heal?: boolean;
  auto_apply_code_patches?: boolean;
  vision_diagnostics?: boolean;
  max_attempts_per_hour?: number;
}

export interface RuntimeSettingPatch {
  active_model?: string;
  routing_mode?: "hybrid" | "offline";
  repo_mode?: RepoUsageMode;
  max_active_skills?: number;
  num_ctx?: number;
  pinned_repos?: string[];
  voice_preset?: string;
}

const INITIAL_RETRY_MS = 2000;
const MAX_RETRY_MS = 15000;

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

export async function safeParseJson(res: Response): Promise<Record<string, unknown>> {
  const raw = await res.text();
  try {
    const parsed = JSON.parse(raw);
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : { ok: false, error: raw };
  } catch {
    return { ok: false, error: `HTTP ${res.status}: ${raw.slice(0, 220) || "empty response"}` };
  }
}

export function useCoreConnection(appendTurn: (turn: ChatTurn) => void) {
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
  const [selfHealStatus, setSelfHealStatus] = useState<SelfHealStatus | null>(null);
  const [selfHealBusy, setSelfHealBusy] = useState(false);
  const [selfHealMsg, setSelfHealMsg] = useState("");
  const [apiKeys, setApiKeys] = useState<ApiKeyStatus[]>([]);
  const [realtimeReady, setRealtimeReady] = useState<{ gemini: boolean; openai: boolean }>({ gemini: false, openai: false });
  const [theme, setTheme] = useState<HudTheme>("spiderman");
  const [voicePreset, setVoicePreset] = useState("neerja_aoede");

  const tokenRef = useRef<string | null>(null);
  tokenRef.current = sessionToken;
  const connectedRef = useRef(false);
  connectedRef.current = connected;
  const retryDelayRef = useRef(INITIAL_RETRY_MS);
  const retryTimerRef = useRef<number | null>(null);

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

  const ensureToken = useCallback(async (): Promise<string | null> => {
    if (tokenRef.current) return tokenRef.current;
    try {
      const sr = await fetch("/api/v1/session");
      if (sr.ok) {
        const sd = await sr.json();
        const tok = String(sd.token ?? "");
        if (tok) {
          tokenRef.current = tok;
          setSessionToken(tok);
          setConnected(true);
          return tok;
        }
      }
    } catch {
      // Loopback offline
    }
    return null;
  }, []);

  const authHeaders = useCallback(
    (json = true): HeadersInit => ({
      ...(json ? { "Content-Type": "application/json" } : {}),
      ...(tokenRef.current ? { Authorization: `Bearer ${tokenRef.current}` } : {}),
    }),
    [],
  );

  const agentOs = useAgentOsData({
    tokenRef,
    ensureToken,
    authHeaders,
    appendTurn,
    pushAudit,
  });
  const winAi = useWinAiData({ tokenRef, ensureToken, authHeaders, pushAudit });

  const refreshPanels = useCallback(async () => {
    const results = await Promise.allSettled([
      fetch("/api/v1/skills"),
      fetch("/api/v1/memory"),
      fetch("/api/v1/telemetry"),
      fetch("/api/v1/repos"),
      fetch("/api/v1/keys"),
      fetch("/api/v1/engines"),
      fetch("/api/v1/self-dev/files"),
      fetch("/api/v1/self-dev/history"),
      fetch("/api/v1/self-heal/status"),
    ]);
    const okRes = (idx: number): Response | null => {
      const entry = results[idx];
      return entry && entry.status === "fulfilled" && entry.value.ok ? entry.value : null;
    };
    try {
      const skRes = okRes(0);
      if (skRes) setSkills((await skRes.json()).skills ?? []);
      const memRes = okRes(1);
      if (memRes) setFacts((await memRes.json()).facts ?? []);
      const telRes = okRes(2);
      if (telRes) {
        const d = await telRes.json();
        setTelemetry(d);
        if (typeof d.online === "boolean") setOnline(d.online);
      }
      const repRes = okRes(3);
      if (repRes) setRepos((await repRes.json()).repos ?? []);
      const keyRes = okRes(4);
      if (keyRes) setApiKeys((await keyRes.json()).keys ?? []);
      const engRes = okRes(5);
      if (engRes) {
        const d = await engRes.json();
        setEngines(Array.isArray(d.engines) ? d.engines : []);
        if (d.summary) setEngineSummary(d.summary as EngineSummary);
      }
      const sdFilesRes = okRes(6);
      if (sdFilesRes) setSelfDevFiles((await sdFilesRes.json()).files ?? []);
      const sdHistRes = okRes(7);
      if (sdHistRes) setSelfDevHistory((await sdHistRes.json()).history ?? []);
      const shRes = okRes(8);
      if (shRes) {
        const sh = (await shRes.json()) as SelfHealStatus;
        if (sh && typeof sh === "object") setSelfHealStatus(sh);
      }
      void agentOs.refreshAgentOs();
      void winAi.refreshWinAi();
    } catch {
      // Offline preview
    }
  }, [agentOs.refreshAgentOs, winAi.refreshWinAi]);

  const connectCore = useCallback(async () => {
    if (retryTimerRef.current !== null) {
      window.clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }
    try {
      const sr = await fetch("/api/v1/session");
      if (sr.ok) {
        const sd = await sr.json();
        if (sd?.token) setSessionToken(String(sd.token));
      }
      const hr = await fetch("/api/v1/health");
      if (!hr.ok) throw new Error("health_failed");
      const data = await hr.json();
      retryDelayRef.current = INITIAL_RETRY_MS;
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
    let cancelled = false;
    const run = async () => {
      await connectCore();
      if (cancelled || connectedRef.current) return;
      const delay = retryDelayRef.current;
      retryDelayRef.current = Math.min(MAX_RETRY_MS, delay * 2);
      retryTimerRef.current = window.setTimeout(() => {
        if (!cancelled && !connectedRef.current) void run();
      }, delay);
    };
    void run();
    return () => {
      cancelled = true;
      if (retryTimerRef.current !== null) {
        window.clearTimeout(retryTimerRef.current);
        retryTimerRef.current = null;
      }
    };
  }, [connectCore]);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let wsRetryTimer: number | null = null;
    let wsDelay = INITIAL_RETRY_MS;
    let cancelled = false;

    const openWs = () => {
      if (cancelled) return;
      try {
        const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
        ws = new WebSocket(`${proto}//${window.location.host}/ws/hud`);
        ws.onopen = () => {
          wsDelay = INITIAL_RETRY_MS;
        };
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
        ws.onclose = () => {
          if (cancelled) return;
          const wait = wsDelay;
          wsDelay = Math.min(MAX_RETRY_MS, wsDelay * 2);
          wsRetryTimer = window.setTimeout(openWs, wait);
        };
      } catch {
        // Offline preview
      }
    };

    openWs();
    return () => {
      cancelled = true;
      if (wsRetryTimer !== null) window.clearTimeout(wsRetryTimer);
      ws?.close();
    };
  }, [pushAudit]);

  const retryConnect = useCallback(() => {
    retryDelayRef.current = INITIAL_RETRY_MS;
    void connectCore();
  }, [connectCore]);

  const killCore = useCallback(async () => {
    setKilled(true);
    setOrbState("IDLE");
    setProposal(null);
    if (tokenRef.current) {
      await fetch("/api/v1/kill", {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ reason: "ui_emergency_stop" }),
      }).catch(() => {});
    }
    pushAudit("kill_switch", "IDLE", "Emergency stop engaged");
  }, [authHeaders, pushAudit]);

  const handleReset = useCallback(async () => {
    setKilled(false);
    if (tokenRef.current) {
      await fetch("/api/v1/resume", { method: "POST", headers: authHeaders(false) }).catch(() => {});
    }
    pushAudit("session_resumed", "IDLE", "Core resumed");
  }, [authHeaders, pushAudit]);

  const updateRuntimeSetting = useCallback(
    async (patch: RuntimeSettingPatch) => {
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
        headers: authHeaders(true),
        body: JSON.stringify(patch),
      }).catch(() => {});
    },
    [authHeaders],
  );

  const handleTogglePin = useCallback(
    async (repoName: string, pinned: boolean) => {
      if (!tokenRef.current) return;
      const res = await fetch("/api/v1/repos/pin", {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ repo: repoName, pinned }),
      }).catch(() => null);
      if (res && res.ok) {
        const d = await safeParseJson(res);
        if (Array.isArray(d.pinned_repos)) setPinnedRepos(d.pinned_repos.map((p: unknown) => String(p)));
      }
    },
    [authHeaders],
  );

  const handleApprove = useCallback(
    async (proposalId: string) => {
      if (!proposal || !tokenRef.current) return;
      const hash = await sha256Hex(canonicalJson(proposal.args));
      const res = await fetch("/api/v1/approve", {
        method: "POST",
        headers: authHeaders(true),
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
      appendTurn({ id: `ap-${Date.now()}`, role: "sprite", text: `Action result: ${JSON.stringify(out)}`, tool: "hitl_approved" });
      pushAudit("approval_granted", "IDLE", `Approved ${proposalId}`);
    },
    [proposal, authHeaders, appendTurn, pushAudit],
  );

  const handleReject = useCallback(
    async (proposalId: string) => {
      if (tokenRef.current) {
        await fetch("/api/v1/reject", {
          method: "POST",
          headers: authHeaders(true),
          body: JSON.stringify({ proposal_id: proposalId }),
        }).catch(() => {});
      }
      setProposal(null);
      pushAudit("approval_rejected", "IDLE", `Rejected ${proposalId}`);
    },
    [authHeaders, pushAudit],
  );

  const handleIngestRepo = useCallback(
    async (url: string) => {
      if (!tokenRef.current) return;
      setRepoBusy(true);
      setRepoMsg("Cloning & indexing safely...");
      try {
        const res = await fetch("/api/v1/repos/ingest", {
          method: "POST",
          headers: authHeaders(true),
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
    },
    [authHeaders, refreshPanels],
  );

  const handleUpdateAllRepos = useCallback(async () => {
    if (!tokenRef.current) return;
    setRepoBusy(true);
    setRepoMsg("Updating ingested repos...");
    try {
      const res = await fetch("/api/v1/repos/update-all", { method: "POST", headers: authHeaders(false) });
      const d = await safeParseJson(res);
      setRepoMsg(`Updated ${String(d.updated ?? 0)}/${String(d.total ?? 0)} repo(s).`);
      void refreshPanels();
    } finally {
      setRepoBusy(false);
    }
  }, [authHeaders, refreshPanels]);

  const handleToggleEngine = useCallback(
    async (repo: string, enabled: boolean) => {
      if (!tokenRef.current) return;
      const res = await fetch("/api/v1/engines/toggle", {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ repo, enabled }),
      }).catch(() => null);
      if (res) {
        const d = await safeParseJson(res);
        setEngineMsg(d.ok ? `${String(d.repo)}: ${d.enabled ? "ON" : "OFF"} (${String(d.status)})` : String(d.error ?? "Blocked"));
        void refreshPanels();
      }
    },
    [authHeaders, refreshPanels],
  );

  const handleProbeEngine = useCallback(
    async (repo: string) => {
      if (!tokenRef.current) return;
      setEngineMsg(`Testing ${repo}...`);
      const res = await fetch("/api/v1/engines/probe", {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ repo }),
      }).catch(() => null);
      if (res) {
        const d = await safeParseJson(res);
        setEngineMsg(`${String(d.repo)} [${String(d.status)}] · files=${String(d.files_on_disk ?? "?")} · ${JSON.stringify(d.live_check ?? {})}`);
      }
    },
    [authHeaders],
  );

  const handleSearchEngineFiles = useCallback(
    async (repo: string, query: string) => {
      if (!tokenRef.current) return;
      setEngineMsg(`Searching ${repo} for "${query}"...`);
      const res = await fetch("/api/v1/engines/search", {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ repo, query, max_hits: 5 }),
      }).catch(() => null);
      if (res) {
        const d = await safeParseJson(res);
        const hits = Array.isArray(d.hits) ? (d.hits as Array<{ file: string; snippet: string }>) : [];
        setEngineMsg(hits.length === 0 ? `No matches for "${query}" in ${repo}.` : hits.map((h) => `${h.file}: ${h.snippet.slice(0, 95)}`).join("\n"));
      }
    },
    [authHeaders],
  );

  const handleSelfDevDraft = useCallback(
    async (path: string, goal: string) => {
      if (!tokenRef.current) return;
      setSelfDevBusy(true);
      setSelfDevMsg(`Reading ${path} and drafting patch...`);
      try {
        const res = await fetch("/api/v1/self-dev/draft", {
          method: "POST",
          headers: authHeaders(true),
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
    },
    [authHeaders],
  );

  const handleSelfDevApply = useCallback(
    async (draftId: string) => {
      if (!tokenRef.current) return;
      setSelfDevBusy(true);
      setSelfDevMsg("Backing up, applying patch, and verifying...");
      try {
        const res = await fetch("/api/v1/self-dev/apply", {
          method: "POST",
          headers: authHeaders(true),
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
    },
    [authHeaders, refreshPanels],
  );

  const handleSelfDevRollback = useCallback(
    async (draftId: string) => {
      if (!tokenRef.current) return;
      setSelfDevBusy(true);
      try {
        const res = await fetch("/api/v1/self-dev/rollback", {
          method: "POST",
          headers: authHeaders(true),
          body: JSON.stringify({ draft_id: draftId }),
        });
        const d = await safeParseJson(res);
        setSelfDevMsg(d.ok ? `Restored backup of ${String(d.restored ?? "")}.` : `Rollback error: ${String(d.error ?? "failed")}`);
        void refreshPanels();
      } finally {
        setSelfDevBusy(false);
      }
    },
    [authHeaders, refreshPanels],
  );

  const handleUpdateSelfHealConfig = useCallback(
    async (patch: SelfHealConfigPatch) => {
      if (!tokenRef.current) return;
      setSelfHealBusy(true);
      try {
        const res = await fetch("/api/v1/self-heal/config", {
          method: "POST",
          headers: authHeaders(true),
          body: JSON.stringify(patch),
        });
        const d = await safeParseJson(res);
        if (res.ok && d.ok !== false) {
          setSelfHealStatus(d as unknown as SelfHealStatus);
          setSelfHealMsg("Self-Heal policy updated.");
          pushAudit("self_heal_config", "IDLE", JSON.stringify(patch));
        } else {
          setSelfHealMsg(`Config error: ${String(d.error ?? d.detail ?? "failed")}`);
        }
      } catch (err) {
        setSelfHealMsg(`Config error: ${String(err)}`);
      } finally {
        setSelfHealBusy(false);
      }
    },
    [authHeaders, pushAudit],
  );

  const handleRunSelfHealDiagnose = useCallback(
    async (question = "") => {
      if (!tokenRef.current) return;
      setSelfHealBusy(true);
      setSelfHealMsg("Running Self-Heal diagnostics...");
      try {
        const res = await fetch("/api/v1/self-heal/diagnose", {
          method: "POST",
          headers: authHeaders(true),
          body: JSON.stringify({ question, use_vision: true }),
        });
        const d = await safeParseJson(res);
        if (res.ok && d.ok) {
          const rt = d.runtime as { status?: string; action?: string } | undefined;
          const vis = d.vision as { ok?: boolean; skipped?: string } | undefined;
          const refs = Array.isArray(d.references) ? d.references.length : 0;
          setSelfHealMsg(
            `Runtime: ${String(rt?.status ?? rt?.action ?? "checked")} · Vision: ${vis?.ok ? "ok" : String(vis?.skipped ?? "skipped")} · Refs: ${refs}`,
          );
          pushAudit("self_heal_diagnose", "IDLE", "Manual Self-Heal diagnose run");
          void refreshPanels();
        } else {
          setSelfHealMsg(`Diagnose error: ${String(d.error ?? d.detail ?? "failed")}`);
        }
      } catch (err) {
        setSelfHealMsg(`Diagnose error: ${String(err)}`);
      } finally {
        setSelfHealBusy(false);
      }
    },
    [authHeaders, pushAudit, refreshPanels],
  );

  const handleSaveKey = useCallback(
    async (keyName: string, value: string) => {
      if (!tokenRef.current) return;
      await fetch("/api/v1/keys", {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ key_name: keyName, value }),
      }).catch(() => {});
      pushAudit("vault_updated", "IDLE", `Updated ${keyName}`);
      void connectCore();
    },
    [authHeaders, pushAudit, connectCore],
  );

  const handleDeleteKey = useCallback(
    async (keyName: string) => {
      if (!tokenRef.current) return;
      await fetch(`/api/v1/keys/${encodeURIComponent(keyName)}`, {
        method: "DELETE",
        headers: authHeaders(false),
      }).catch(() => {});
      pushAudit("vault_cleared", "IDLE", `Cleared ${keyName}`);
      void connectCore();
    },
    [authHeaders, pushAudit, connectCore],
  );

  return {
    orbState,
    setOrbState,
    activity,
    killed,
    connected,
    setConnected,
    ollamaOk,
    online,
    activeModel,
    availableModels,
    routingMode,
    telemetry,
    proposal,
    setProposal,
    audit,
    skills,
    facts,
    repos,
    repoBusy,
    repoMsg,
    repoMode,
    maxActiveSkills,
    numCtx,
    pinnedRepos,
    engines,
    engineSummary,
    engineMsg,
    selfDevFiles,
    selfDevDraft,
    setSelfDevDraft,
    selfDevHistory,
    selfDevBusy,
    selfDevMsg,
    selfHealStatus,
    selfHealBusy,
    selfHealMsg,
    apiKeys,
    realtimeReady,
    theme,
    setTheme,
    voicePreset,
    setVoicePreset,
    tokenRef,
    ensureToken,
    pushAudit,
    refreshPanels,
    connectCore,
    retryConnect,
    killCore,
    handleReset,
    updateRuntimeSetting,
    handleTogglePin,
    handleApprove,
    handleReject,
    handleIngestRepo,
    handleUpdateAllRepos,
    handleToggleEngine,
    handleProbeEngine,
    handleSearchEngineFiles,
    handleSelfDevDraft,
    handleSelfDevApply,
    handleSelfDevRollback,
    handleUpdateSelfHealConfig,
    handleRunSelfHealDiagnose,
    handleSaveKey,
    handleDeleteKey,
    ...agentOs,
    ...winAi,
  };
}
