import { type MutableRefObject, useCallback, useState } from "react";
import type {
  ActivityTag,
  OrbState,
  WinAiAuditEntry,
  WinAiKgFact,
  WinAiQuarantineResult,
  WinAiRagHit,
  WinAiSkill,
  WinAiStatus,
} from "../types";

async function parseWinAiJson(res: Response): Promise<Record<string, unknown>> {
  const raw = await res.text();
  try {
    const parsed = JSON.parse(raw);
    return typeof parsed === "object" && parsed !== null
      ? (parsed as Record<string, unknown>)
      : { ok: false, error: raw };
  } catch {
    return { ok: false, error: `HTTP ${res.status}: ${raw.slice(0, 180) || "empty response"}` };
  }
}

export interface UseWinAiDataOptions {
  tokenRef: MutableRefObject<string | null>;
  ensureToken: () => Promise<string | null>;
  authHeaders: (json?: boolean) => HeadersInit;
  pushAudit: (eventType: string, state: OrbState, summary: string, act?: ActivityTag) => void;
}

export interface WinAiKgInput {
  subject: string;
  predicate: string;
  object: string;
  valid_from?: string;
}

export function useWinAiData({ tokenRef, ensureToken, authHeaders, pushAudit }: UseWinAiDataOptions) {
  const [winAiStatus, setWinAiStatus] = useState<WinAiStatus | null>(null);
  const [winAiAudit, setWinAiAudit] = useState<WinAiAuditEntry[]>([]);
  const [winAiAuditOk, setWinAiAuditOk] = useState<boolean | null>(null);
  const [winAiSkills, setWinAiSkills] = useState<WinAiSkill[]>([]);
  const [winAiKgFacts, setWinAiKgFacts] = useState<WinAiKgFact[]>([]);
  const [winAiRagHits, setWinAiRagHits] = useState<WinAiRagHit[]>([]);
  const [winAiQuarantine, setWinAiQuarantine] = useState<WinAiQuarantineResult | null>(null);
  const [winAiBusy, setWinAiBusy] = useState(false);
  const [winAiMsg, setWinAiMsg] = useState("");

  const refreshWinAi = useCallback(async () => {
    const results = await Promise.allSettled([
      fetch("/api/v1/winai/status"),
      fetch("/api/v1/winai/audit?limit=30"),
      fetch("/api/v1/winai/skills"),
    ]);
    const okRes = (idx: number): Response | null => {
      const entry = results[idx];
      return entry && entry.status === "fulfilled" && entry.value.ok ? entry.value : null;
    };
    try {
      const stRes = okRes(0);
      setWinAiStatus(stRes ? ((await stRes.json()) as WinAiStatus) : null);
      const auRes = okRes(1);
      if (auRes) {
        const d = await auRes.json();
        setWinAiAuditOk(typeof d.integrity_ok === "boolean" ? d.integrity_ok : null);
        setWinAiAudit(Array.isArray(d.entries) ? (d.entries as WinAiAuditEntry[]) : []);
      }
      const skRes = okRes(2);
      if (skRes) {
        const d = await skRes.json();
        setWinAiSkills(Array.isArray(d.skills) ? (d.skills as WinAiSkill[]) : []);
      }
    } catch {
      // Offline preview or backend route not yet mounted
    }
  }, []);

  const requireAuth = useCallback(async (): Promise<boolean> => {
    const tok = tokenRef.current ?? (await ensureToken());
    if (!tok) {
      setWinAiMsg("Core API offline — start SpriteAssistant first.");
      return false;
    }
    return true;
  }, [ensureToken, tokenRef]);

  const handleVerifyWinAiAudit = useCallback(async () => {
    setWinAiBusy(true);
    try {
      const res = await fetch("/api/v1/winai/audit?limit=30");
      if (!res.ok) {
        setWinAiMsg(`Audit verify unavailable (HTTP ${res.status}).`);
        return;
      }
      const d = await res.json();
      const ok = Boolean(d.integrity_ok);
      const count = typeof d.count === "number" ? d.count : 0;
      setWinAiAuditOk(ok);
      setWinAiAudit(Array.isArray(d.entries) ? (d.entries as WinAiAuditEntry[]) : []);
      setWinAiMsg(ok ? `Audit chain VALID (${count} entries).` : `Audit chain TAMPERED (${count} entries)!`);
      void refreshWinAi();
    } catch {
      setWinAiMsg("Audit endpoint offline.");
    } finally {
      setWinAiBusy(false);
    }
  }, [refreshWinAi]);

  const handleQuarantineScan = useCallback(
    async (sourceKind: string, text: string) => {
      if (!(await requireAuth())) return;
      setWinAiBusy(true);
      try {
        const res = await fetch("/api/v1/winai/quarantine", {
          method: "POST",
          headers: authHeaders(true),
          body: JSON.stringify({ source_kind: sourceKind, text }),
        });
        const d = await parseWinAiJson(res);
        const result: WinAiQuarantineResult = {
          ok: Boolean(d.ok),
          taint: String(d.taint ?? "UNTRUSTED"),
          injection_flags: Array.isArray(d.injection_flags) ? d.injection_flags.map(String) : [],
          summary: (d.summary as string | Record<string, unknown>) ?? "",
          blocked_sinks: Array.isArray(d.blocked_sinks) ? d.blocked_sinks.map(String) : [],
          error: typeof d.error === "string" ? d.error : undefined,
        };
        setWinAiQuarantine(result);
        setWinAiMsg(
          result.injection_flags.length > 0
            ? `Quarantine flagged: ${result.injection_flags.join(", ")}`
            : `Scanned (${result.taint}) — no injection flags.`,
        );
        pushAudit("winai_quarantine", "IDLE", `${sourceKind}: ${result.injection_flags.length} flags`, "SENTRY");
      } catch (err) {
        setWinAiMsg(`Quarantine scan failed: ${String(err)}`);
      } finally {
        setWinAiBusy(false);
      }
    },
    [authHeaders, pushAudit, requireAuth],
  );

  const handleAddKgFact = useCallback(
    async (payload: WinAiKgInput) => {
      if (!(await requireAuth())) return;
      setWinAiBusy(true);
      try {
        const body = payload.valid_from ? payload : { subject: payload.subject, predicate: payload.predicate, object: payload.object };
        const res = await fetch("/api/v1/winai/kg", {
          method: "POST",
          headers: authHeaders(true),
          body: JSON.stringify(body),
        });
        const d = await parseWinAiJson(res);
        if (res.ok && d.ok !== false) {
          setWinAiMsg(`KG stored: ${payload.subject} ${payload.predicate} ${payload.object}`);
          const q = await fetch(`/api/v1/winai/kg?subject=${encodeURIComponent(payload.subject)}`);
          if (q.ok) setWinAiKgFacts(((await q.json()).facts as WinAiKgFact[]) ?? []);
          void refreshWinAi();
        } else {
          setWinAiMsg(`KG add error: ${String(d.error ?? d.detail ?? res.status)}`);
        }
      } catch (err) {
        setWinAiMsg(`KG error: ${String(err)}`);
      } finally {
        setWinAiBusy(false);
      }
    },
    [authHeaders, refreshWinAi, requireAuth],
  );

  const handleLookupKg = useCallback(async (subject: string, validAt: string) => {
    setWinAiBusy(true);
    try {
      const params = new URLSearchParams();
      if (subject.trim()) params.set("subject", subject.trim());
      if (validAt.trim()) params.set("valid_at", validAt.trim());
      const res = await fetch(`/api/v1/winai/kg?${params.toString()}`);
      if (!res.ok) {
        setWinAiMsg(`KG lookup unavailable (HTTP ${res.status}).`);
        return;
      }
      const d = await res.json();
      const facts = Array.isArray(d.facts) ? (d.facts as WinAiKgFact[]) : [];
      setWinAiKgFacts(facts);
      setWinAiMsg(`KG returned ${facts.length} fact(s).`);
    } catch {
      setWinAiMsg("KG endpoint offline.");
    } finally {
      setWinAiBusy(false);
    }
  }, []);

  const handleRagSearch = useCallback(async (query: string, limit = 5) => {
    setWinAiBusy(true);
    try {
      const res = await fetch(`/api/v1/winai/rag?q=${encodeURIComponent(query)}&limit=${limit}`);
      if (!res.ok) {
        setWinAiMsg(`RAG search unavailable (HTTP ${res.status}).`);
        return;
      }
      const d = await res.json();
      const hits = Array.isArray(d.hits) ? (d.hits as WinAiRagHit[]) : [];
      setWinAiRagHits(hits);
      setWinAiMsg(`Hybrid RRF found ${hits.length} hit(s).`);
    } catch {
      setWinAiMsg("RAG endpoint offline.");
    } finally {
      setWinAiBusy(false);
    }
  }, []);

  const handleForgeSampleSkills = useCallback(async () => {
    if (!(await requireAuth())) return;
    setWinAiBusy(true);
    try {
      const res = await fetch("/api/v1/winai/skills/forge-samples", {
        method: "POST",
        headers: authHeaders(false),
      });
      const d = await parseWinAiJson(res);
      if (res.ok && d.ok !== false) {
        const count = Array.isArray(d.forged) ? d.forged.length : 0;
        setWinAiMsg(`Forged & sandbox-verified ${count} sample skill(s).`);
        pushAudit("winai_forge_samples", "IDLE", `Forged ${count} skills`, "CODE");
        void refreshWinAi();
      } else {
        setWinAiMsg(`Forge failed: ${String(d.error ?? d.detail ?? res.status)}`);
      }
    } catch (err) {
      setWinAiMsg(`Forge error: ${String(err)}`);
    } finally {
      setWinAiBusy(false);
    }
  }, [authHeaders, pushAudit, refreshWinAi, requireAuth]);

  const handleWinAiKill = useCallback(
    async (reason = "hud_zero_trust_kill") => {
      if (!(await requireAuth())) return;
      await fetch("/api/v1/winai/kill", {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ reason }),
      }).catch(() => {});
      void refreshWinAi();
    },
    [authHeaders, refreshWinAi, requireAuth],
  );

  const handleWinAiResume = useCallback(
    async (reason = "hud_zero_trust_resume") => {
      if (!(await requireAuth())) return;
      await fetch("/api/v1/winai/resume", {
        method: "POST",
        headers: authHeaders(true),
        body: JSON.stringify({ reason }),
      }).catch(() => {});
      void refreshWinAi();
    },
    [authHeaders, refreshWinAi, requireAuth],
  );

  return {
    winAiStatus,
    winAiAudit,
    winAiAuditOk,
    winAiSkills,
    winAiKgFacts,
    winAiRagHits,
    winAiQuarantine,
    winAiBusy,
    winAiMsg,
    refreshWinAi,
    handleVerifyWinAiAudit,
    handleQuarantineScan,
    handleAddKgFact,
    handleLookupKg,
    handleRagSearch,
    handleForgeSampleSkills,
    handleWinAiKill,
    handleWinAiResume,
  };
}
