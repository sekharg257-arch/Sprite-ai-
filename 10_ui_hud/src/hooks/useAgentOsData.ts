import { type MutableRefObject, useCallback, useState } from "react";
import type {
  ActivityTag,
  AgentJob,
  BackupCreateResult,
  BackupEntry,
  BotSpecItem,
  ChatTurn,
  MemoryDecision,
  MemoryEpisode,
  OrbState,
} from "../types";

async function parseJsonSafe(res: Response): Promise<Record<string, unknown>> {
  const raw = await res.text();
  try {
    const parsed = JSON.parse(raw);
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : { ok: false, error: raw };
  } catch {
    return { ok: false, error: `HTTP ${res.status}: ${raw.slice(0, 180) || "empty response"}` };
  }
}

export interface UseAgentOsDataOptions {
  tokenRef: MutableRefObject<string | null>;
  ensureToken: () => Promise<string | null>;
  authHeaders: (json?: boolean) => HeadersInit;
  appendTurn: (turn: ChatTurn) => void;
  pushAudit: (eventType: string, state: OrbState, summary: string, act?: ActivityTag) => void;
}

export function useAgentOsData({
  tokenRef,
  ensureToken,
  authHeaders,
  appendTurn,
  pushAudit,
}: UseAgentOsDataOptions) {
  const [decisions, setDecisions] = useState<MemoryDecision[]>([]);
  const [episodes, setEpisodes] = useState<MemoryEpisode[]>([]);
  const [memoryMsg, setMemoryMsg] = useState("");
  const [backups, setBackups] = useState<BackupEntry[]>([]);
  const [lastBackup, setLastBackup] = useState<BackupCreateResult | null>(null);
  const [backupBusy, setBackupBusy] = useState(false);
  const [backupMsg, setBackupMsg] = useState("");
  const [jobs, setJobs] = useState<AgentJob[]>([]);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [jobsBusy, setJobsBusy] = useState(false);
  const [jobsMsg, setJobsMsg] = useState("");
  const [bots, setBots] = useState<BotSpecItem[]>([]);
  const [botsBusy, setBotsBusy] = useState(false);
  const [botsMsg, setBotsMsg] = useState("");

  const refreshAgentOs = useCallback(async () => {
    const results = await Promise.allSettled([
      fetch("/api/v1/memory/decisions?q=&limit=30"),
      fetch("/api/v1/memory/episodes?days=7&limit=30"),
      fetch("/api/v1/backup/list"),
      fetch("/api/v1/jobs?limit=30"),
      fetch("/api/v1/bots"),
    ]);
    const okRes = (idx: number): Response | null => {
      const entry = results[idx];
      return entry && entry.status === "fulfilled" && entry.value.ok ? entry.value : null;
    };
    try {
      const decRes = okRes(0);
      if (decRes) {
        const d = await decRes.json();
        setDecisions(Array.isArray(d.decisions) ? (d.decisions as MemoryDecision[]) : []);
      }
      const epRes = okRes(1);
      if (epRes) {
        const d = await epRes.json();
        const items = Array.isArray(d.episodes) ? d.episodes : Array.isArray(d.timeline) ? d.timeline : [];
        setEpisodes(items as MemoryEpisode[]);
      }
      const bkRes = okRes(2);
      if (bkRes) {
        const d = await bkRes.json();
        setBackups(Array.isArray(d.backups) ? (d.backups as BackupEntry[]) : []);
      }
      const jbRes = okRes(3);
      if (jbRes) {
        const d = await jbRes.json();
        setJobs(Array.isArray(d.jobs) ? (d.jobs as AgentJob[]) : []);
        setActiveJobId(typeof d.active_job_id === "string" ? d.active_job_id : null);
      }
      const btRes = okRes(4);
      if (btRes) {
        const d = await btRes.json();
        setBots(Array.isArray(d.bots) ? (d.bots as BotSpecItem[]) : []);
      }
    } catch {
      // Offline preview or endpoint not yet mounted
    }
  }, []);

  const handleSearchDecisions = useCallback(async (query: string) => {
    try {
      const res = await fetch(`/api/v1/memory/decisions?q=${encodeURIComponent(query)}&limit=30`);
      if (!res.ok) return;
      const d = await res.json();
      setDecisions(Array.isArray(d.decisions) ? (d.decisions as MemoryDecision[]) : []);
    } catch {
      // Keep client-filtered cached decisions when offline
    }
  }, []);

  const handleLogDecision = useCallback(
    async (payload: { topic: string; decision: string; rationale?: string; tags?: string }) => {
      const tok = tokenRef.current ?? (await ensureToken());
      if (!tok) {
        setMemoryMsg("Core API offline — start SpriteAssistant to save decisions.");
        return;
      }
      try {
        const res = await fetch("/api/v1/memory/decisions", {
          method: "POST",
          headers: authHeaders(true),
          body: JSON.stringify(payload),
        });
        const d = await parseJsonSafe(res);
        if (res.ok && d.ok !== false) {
          setMemoryMsg(`Logged decision: ${payload.topic}`);
          pushAudit("decision_logged", "IDLE", payload.topic);
          await handleSearchDecisions("");
        } else {
          setMemoryMsg(`Could not log decision: ${String(d.error ?? d.detail ?? res.status)}`);
        }
      } catch (err) {
        setMemoryMsg(`Decision error: ${String(err)}`);
      }
    },
    [authHeaders, ensureToken, handleSearchDecisions, pushAudit, tokenRef],
  );

  const handleRefreshEpisodes = useCallback(async (days = 7) => {
    try {
      const res = await fetch(`/api/v1/memory/episodes?days=${days}&limit=30`);
      if (!res.ok) return;
      const d = await res.json();
      const items = Array.isArray(d.episodes) ? d.episodes : Array.isArray(d.timeline) ? d.timeline : [];
      setEpisodes(items as MemoryEpisode[]);
    } catch {
      // Offline preview
    }
  }, []);

  const handleCreateBackup = useCallback(async () => {
    const tok = tokenRef.current ?? (await ensureToken());
    if (!tok) {
      setBackupMsg("Core API offline — start SpriteAssistant to create a local backup.");
      return;
    }
    setBackupBusy(true);
    setBackupMsg("Creating local backup (excludes vault secrets)...");
    try {
      const res = await fetch("/api/v1/backup/create", { method: "POST", headers: authHeaders(false) });
      const d = await parseJsonSafe(res);
      if (res.ok && d.ok !== false) {
        const result: BackupCreateResult = {
          ok: true,
          backup_path: typeof d.backup_path === "string" ? d.backup_path : undefined,
          bytes: typeof d.bytes === "number" ? d.bytes : undefined,
          kept: typeof d.kept === "number" ? d.kept : undefined,
          excluded: Array.isArray(d.excluded) ? d.excluded.map(String) : ["vault/*.dpapi"],
        };
        setLastBackup(result);
        setBackupMsg("Backup created — excludes vault secrets.");
        pushAudit("backup_created", "IDLE", result.backup_path ?? "local backup");
        void refreshAgentOs();
      } else {
        setLastBackup({ ok: false, error: String(d.error ?? d.detail ?? res.status) });
        setBackupMsg(`Backup failed: ${String(d.error ?? d.detail ?? res.status)}`);
      }
    } catch (err) {
      setLastBackup({ ok: false, error: String(err) });
      setBackupMsg(`Backup error: ${String(err)}`);
    } finally {
      setBackupBusy(false);
    }
  }, [authHeaders, ensureToken, pushAudit, refreshAgentOs, tokenRef]);

  const handleCreateJob = useCallback(
    async (payload: { title: string; goal: string; bot_id: string }) => {
      const tok = tokenRef.current ?? (await ensureToken());
      if (!tok) {
        setJobsMsg("Core API offline — start SpriteAssistant to enqueue jobs.");
        return;
      }
      setJobsBusy(true);
      try {
        const res = await fetch("/api/v1/jobs", {
          method: "POST",
          headers: authHeaders(true),
          body: JSON.stringify(payload),
        });
        const d = await parseJsonSafe(res);
        if (res.ok && d.ok !== false) {
          setJobsMsg(`Enqueued job "${payload.title}" (${payload.bot_id}).`);
          pushAudit("job_created", "IDLE", payload.title);
          void refreshAgentOs();
        } else {
          setJobsMsg(`Job enqueue failed: ${String(d.error ?? d.detail ?? res.status)}`);
        }
      } catch (err) {
        setJobsMsg(`Job error: ${String(err)}`);
      } finally {
        setJobsBusy(false);
      }
    },
    [authHeaders, ensureToken, pushAudit, refreshAgentOs, tokenRef],
  );

  const handleCancelJob = useCallback(
    async (jobId: string) => {
      const tok = tokenRef.current ?? (await ensureToken());
      if (!tok || !jobId) return;
      setJobsBusy(true);
      try {
        const res = await fetch(`/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`, {
          method: "POST",
          headers: authHeaders(false),
        });
        const d = await parseJsonSafe(res);
        setJobsMsg(res.ok && d.ok !== false ? `Cancelled job ${jobId}.` : `Cancel failed: ${String(d.error ?? d.detail ?? res.status)}`);
        pushAudit("job_cancelled", "IDLE", jobId);
        void refreshAgentOs();
      } catch (err) {
        setJobsMsg(`Cancel error: ${String(err)}`);
      } finally {
        setJobsBusy(false);
      }
    },
    [authHeaders, ensureToken, pushAudit, refreshAgentOs, tokenRef],
  );

  const handleResumeJob = useCallback(
    async (jobId: string) => {
      const tok = tokenRef.current ?? (await ensureToken());
      if (!tok || !jobId) return;
      setJobsBusy(true);
      try {
        const res = await fetch(`/api/v1/jobs/${encodeURIComponent(jobId)}/resume`, {
          method: "POST",
          headers: authHeaders(false),
        });
        const d = await parseJsonSafe(res);
        setJobsMsg(res.ok && d.ok !== false ? `Resumed job ${jobId}.` : `Resume failed: ${String(d.error ?? d.detail ?? res.status)}`);
        pushAudit("job_resumed", "IDLE", jobId);
        void refreshAgentOs();
      } catch (err) {
        setJobsMsg(`Resume error: ${String(err)}`);
      } finally {
        setJobsBusy(false);
      }
    },
    [authHeaders, ensureToken, pushAudit, refreshAgentOs, tokenRef],
  );

  const handleRunBot = useCallback(
    async (botId: string, prompt: string) => {
      const tok = tokenRef.current ?? (await ensureToken());
      if (!tok) {
        setBotsMsg("Core API offline — start SpriteAssistant to run bots.");
        return;
      }
      setBotsBusy(true);
      setBotsMsg(`Running ${botId} bot...`);
      try {
        const res = await fetch(`/api/v1/bots/${encodeURIComponent(botId)}/run`, {
          method: "POST",
          headers: authHeaders(true),
          body: JSON.stringify({ prompt }),
        });
        const d = await parseJsonSafe(res);
        if (res.ok && d.ok !== false) {
          const reply = String(d.reply ?? d.message ?? d.status ?? "Bot run finished.");
          setBotsMsg(`${botId}: ${reply.slice(0, 180)}`);
          appendTurn({ id: `bot-${Date.now()}`, role: "sprite", text: reply, model: `bot:${botId}` });
          pushAudit("bot_run", "IDLE", `${botId}: ${prompt.slice(0, 60)}`);
          void refreshAgentOs();
        } else {
          setBotsMsg(`Bot error: ${String(d.error ?? d.detail ?? res.status)}`);
        }
      } catch (err) {
        setBotsMsg(`Bot error: ${String(err)}`);
      } finally {
        setBotsBusy(false);
      }
    },
    [appendTurn, authHeaders, ensureToken, pushAudit, refreshAgentOs, tokenRef],
  );

  return {
    decisions,
    episodes,
    memoryMsg,
    backups,
    lastBackup,
    backupBusy,
    backupMsg,
    jobs,
    activeJobId,
    jobsBusy,
    jobsMsg,
    bots,
    botsBusy,
    botsMsg,
    refreshAgentOs,
    handleSearchDecisions,
    handleLogDecision,
    handleRefreshEpisodes,
    handleCreateBackup,
    handleCreateJob,
    handleCancelJob,
    handleResumeJob,
    handleRunBot,
  };
}
