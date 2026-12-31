import { type FormEvent, useState } from "react";
import type { WinAiAuditEntry, WinAiKgFact, WinAiQuarantineResult, WinAiRagHit, WinAiSkill, WinAiStatus } from "../types";

const SOURCE_KINDS = ["email", "web_dom", "pdf", "file", "comms"] as const;

export interface WinAiSecurityPanelProps {
  status: WinAiStatus | null;
  auditEntries: WinAiAuditEntry[];
  auditOk: boolean | null;
  skills: WinAiSkill[];
  kgFacts: WinAiKgFact[];
  ragHits: WinAiRagHit[];
  quarantineResult: WinAiQuarantineResult | null;
  busy: boolean;
  statusMsg: string;
  onVerifyAudit: () => void;
  onForgeSamples: () => void;
  onQuarantineScan: (sourceKind: string, text: string) => void;
  onAddKgFact: (payload: { subject: string; predicate: string; object: string; valid_from?: string }) => void;
  onLookupKg: (subject: string, validAt: string) => void;
  onRagSearch: (query: string) => void;
}

function StatusGrid({ status, auditOk }: { status: WinAiStatus | null; auditOk: boolean | null }) {
  const valid = auditOk ?? status?.audit_chain_valid ?? false;
  const offline = !status?.available;
  const keyId = status?.lease_key_id ? status.lease_key_id.slice(0, 12) : "—";
  const counts = status
    ? `${status.kg_facts_count} / ${status.rag_chunks_count} / ${status.approved_skills_count}/${status.forged_skills_count}`
    : "0 / 0 / 0";

  return (
    <div className="grid grid-cols-2 gap-2">
      <div className="rounded-xl border border-white/10 bg-slate-950/60 p-2">
        <div className="text-[9px] uppercase tracking-[0.18em] text-slate-400">Kill Epoch</div>
        <div className="mt-0.5 flex items-center justify-between gap-1">
          <span className="font-mono text-sm font-bold text-slate-100" data-testid="winai-kill-epoch">
            {offline ? "OFF" : `e${status.kill_epoch}`}
          </span>
          {!offline && (
            <span className={`rounded px-1.5 py-0.5 text-[9px] font-bold uppercase ${status.killed ? "bg-rose-500/25 text-rose-300" : "bg-emerald-500/20 text-emerald-300"}`}>
              {status.killed ? "KILLED" : "ARMED"}
            </span>
          )}
        </div>
      </div>
      <div className="rounded-xl border border-white/10 bg-slate-950/60 p-2">
        <div className="text-[9px] uppercase tracking-[0.18em] text-slate-400">Audit Chain</div>
        <div className={`mt-0.5 text-sm font-bold ${offline ? "text-slate-400" : valid ? "text-emerald-300" : "text-rose-300"}`} data-testid="winai-audit-status">
          {offline ? "OFFLINE" : valid ? "VALID" : "TAMPERED"}
        </div>
      </div>
      <div className="rounded-xl border border-white/10 bg-slate-950/60 p-2">
        <div className="text-[9px] uppercase tracking-[0.18em] text-slate-400">Ed25519 Key ID</div>
        <div className="mt-0.5 truncate font-mono text-[11px] text-slate-200" data-testid="winai-key-id">{keyId}</div>
      </div>
      <div className="rounded-xl border border-white/10 bg-slate-950/60 p-2">
        <div className="text-[9px] uppercase tracking-[0.18em] text-slate-400">KG / RAG / Skills</div>
        <div className="mt-0.5 font-mono text-[11px] text-slate-200">{counts}</div>
      </div>
    </div>
  );
}

function QuarantineSection({
  result,
  busy,
  onScan,
}: {
  result: WinAiQuarantineResult | null;
  busy: boolean;
  onScan: (sourceKind: string, text: string) => void;
}) {
  const [sourceKind, setSourceKind] = useState<string>("email");
  const [text, setText] = useState("");
  const summaryText = result
    ? typeof result.summary === "string"
      ? result.summary
      : JSON.stringify(result.summary)
    : "";

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!text.trim() || busy) return;
    onScan(sourceKind, text.trim());
  };

  return (
    <div className="space-y-2 rounded-xl border border-white/10 bg-slate-950/50 p-2.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[10px] font-bold uppercase tracking-[0.18em] text-slate-200">IFC Quarantine Scanner</span>
        <select aria-label="Quarantine Source" value={sourceKind} onChange={(e) => setSourceKind(e.target.value)} className="rounded border border-white/15 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-100">
          {SOURCE_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
        </select>
      </div>
      <form onSubmit={submit} className="space-y-1.5">
        <textarea rows={2} value={text} onChange={(e) => setText(e.target.value)} placeholder="Paste untrusted email, DOM, PDF, or file text..." className="w-full rounded border border-white/15 bg-slate-900 px-2 py-1 text-[11px] text-slate-100 placeholder-slate-500 focus:outline-none" />
        <button type="submit" disabled={busy || !text.trim()} className="rounded-lg bg-rose-600 px-3 py-1 text-[10px] font-bold text-white hover:bg-rose-500 disabled:opacity-40">Scan</button>
      </form>
      {result && (
        <div className="space-y-1 rounded-lg border border-white/10 bg-slate-900/70 p-2 text-[10px]" data-testid="winai-quarantine-result">
          <div className="flex items-center justify-between">
            <span className="font-bold text-amber-300">{result.taint}</span>
            <span className={result.injection_flags.length > 0 ? "font-bold text-rose-300" : "text-emerald-300"}>
              {result.injection_flags.length > 0 ? result.injection_flags.join(", ") : "Clean"}
            </span>
          </div>
          {summaryText && <p className="break-words text-slate-300">{summaryText}</p>}
          {result.blocked_sinks.length > 0 && <div className="text-[9px] text-slate-400">Blocked sinks: {result.blocked_sinks.join(", ")}</div>}
        </div>
      )}
    </div>
  );
}

function KgSection({
  facts,
  busy,
  onAdd,
  onLookup,
}: {
  facts: WinAiKgFact[];
  busy: boolean;
  onAdd: (payload: { subject: string; predicate: string; object: string; valid_from?: string }) => void;
  onLookup: (subject: string, validAt: string) => void;
}) {
  const [subject, setSubject] = useState("");
  const [predicate, setPredicate] = useState("");
  const [obj, setObj] = useState("");
  const [validAt, setValidAt] = useState("");

  const addFact = (e: FormEvent) => {
    e.preventDefault();
    if (!subject.trim() || !predicate.trim() || !obj.trim() || busy) return;
    onAdd({ subject: subject.trim(), predicate: predicate.trim(), object: obj.trim(), valid_from: validAt.trim() || undefined });
    setObj("");
  };

  return (
    <div className="space-y-2 rounded-xl border border-white/10 bg-slate-950/50 p-2.5">
      <div className="text-[10px] font-bold uppercase tracking-[0.18em] text-slate-200">Bi-Temporal KG</div>
      <form onSubmit={addFact} className="grid grid-cols-3 gap-1">
        <input type="text" value={subject} onChange={(e) => setSubject(e.target.value)} placeholder="Subject" className="rounded border border-white/15 bg-slate-900 px-1.5 py-1 text-[10px] text-slate-100" />
        <input type="text" value={predicate} onChange={(e) => setPredicate(e.target.value)} placeholder="Predicate" className="rounded border border-white/15 bg-slate-900 px-1.5 py-1 text-[10px] text-slate-100" />
        <input type="text" value={obj} onChange={(e) => setObj(e.target.value)} placeholder="Object" className="rounded border border-white/15 bg-slate-900 px-1.5 py-1 text-[10px] text-slate-100" />
        <input type="text" value={validAt} onChange={(e) => setValidAt(e.target.value)} placeholder="as of ISO (optional)" className="col-span-2 rounded border border-white/15 bg-slate-900 px-1.5 py-1 text-[10px] text-slate-100" />
        <div className="flex gap-1">
          <button type="submit" disabled={busy || !subject.trim() || !predicate.trim() || !obj.trim()} className="flex-1 rounded bg-sky-600 px-1.5 py-1 text-[10px] font-bold text-white disabled:opacity-40">Add</button>
          <button type="button" disabled={busy} onClick={() => onLookup(subject, validAt)} className="flex-1 rounded border border-white/20 px-1.5 py-1 text-[10px] text-slate-200 disabled:opacity-40">Lookup</button>
        </div>
      </form>
      {facts.length > 0 && (
        <ul className="max-h-24 space-y-1 overflow-y-auto text-[10px]">
          {facts.slice(0, 8).map((f, i) => (
            <li key={f.fact_id ?? `${f.subject}-${i}`} className="rounded border border-white/10 bg-slate-900/60 px-2 py-1 text-slate-200">
              <span className="font-semibold">{f.subject}</span> · {f.predicate} · <span className="hud-accent-text">{f.object}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function RagSection({ hits, busy, onSearch }: { hits: WinAiRagHit[]; busy: boolean; onSearch: (q: string) => void }) {
  const [query, setQuery] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!query.trim() || busy) return;
    onSearch(query.trim());
  };

  return (
    <div className="space-y-2 rounded-xl border border-white/10 bg-slate-950/50 p-2.5">
      <div className="text-[10px] font-bold uppercase tracking-[0.18em] text-slate-200">Hybrid RRF Search</div>
      <form onSubmit={submit} className="flex gap-1.5">
        <input type="text" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search hybrid memory..." className="min-w-0 flex-1 rounded border border-white/15 bg-slate-900 px-2 py-1 text-[10px] text-slate-100" />
        <button type="submit" disabled={busy || !query.trim()} className="rounded bg-emerald-600 px-2.5 py-1 text-[10px] font-bold text-white disabled:opacity-40">Search</button>
      </form>
      {hits.length > 0 && (
        <ul className="max-h-24 space-y-1 overflow-y-auto text-[10px]">
          {hits.map((h, i) => (
            <li key={h.chunk_id ?? `hit-${i}`} className="rounded border border-white/10 bg-slate-900/60 px-2 py-1 text-slate-200">
              <div className="flex justify-between text-[9px] text-slate-400">
                <span>{h.source || "memory"}</span>
                <span>{typeof (h.rrf_score ?? h.score) === "number" ? (h.rrf_score ?? h.score)?.toFixed(3) : ""}</span>
              </div>
              <p className="line-clamp-2 break-words">{h.text}</p>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function SkillsAuditStrip({ skills, entries }: { skills: WinAiSkill[]; entries: WinAiAuditEntry[] }) {
  if (skills.length === 0 && entries.length === 0) return null;
  return (
    <div className="space-y-2 rounded-xl border border-white/10 bg-slate-950/50 p-2.5 text-[10px]">
      {skills.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {skills.slice(0, 6).map((sk) => (
            <span key={`${sk.skill_id}-${sk.version ?? 1}`} className="rounded border border-white/15 bg-slate-900/70 px-1.5 py-0.5 text-[9px] text-slate-200">
              {sk.name || sk.skill_id} · {sk.status}
            </span>
          ))}
        </div>
      )}
      {entries.length > 0 && (
        <ul className="max-h-20 space-y-1 overflow-y-auto text-[9px] text-slate-300">
          {entries.slice(0, 4).map((ev, i) => (
            <li key={`${ev.seq ?? i}-${ev.ts ?? "t"}`} className="truncate">
              <span className="font-semibold text-slate-100">{ev.action ?? "event"}</span> · {ev.outcome ?? "ok"} {ev.actor ? `(${ev.actor})` : ""}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function WinAiSecurityPanel(props: WinAiSecurityPanelProps) {
  const { status } = props;
  const pwaUrl = status?.pwa_url || "/pwa/";
  const tgLabel = status?.telegram_locked ? "Locked" : "Not configured";

  return (
    <section className="hud-card space-y-3 p-3.5 text-xs text-slate-200" aria-label="Zero-Trust WinAI-OS Security Panel">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h3 className="hud-accent-text text-[11px] font-bold uppercase tracking-[0.2em]">Zero-Trust · WinAI-OS</h3>
          <p className="mt-0.5 text-[10px] text-slate-400">Ed25519 leases, IFC taint guard, bi-temporal KG &amp; skills</p>
        </div>
        <span data-testid="winai-telegram-badge" className={`rounded-full border px-2 py-0.5 text-[9px] font-bold uppercase ${status?.telegram_locked ? "border-emerald-400/40 bg-emerald-500/15 text-emerald-300" : "border-white/15 bg-slate-900/70 text-slate-400"}`}>
          TG: {tgLabel}
        </span>
      </div>

      <StatusGrid status={status} auditOk={props.auditOk} />

      <div className="flex flex-wrap items-center gap-1.5">
        <a href={pwaUrl} target="_blank" rel="noreferrer" className="rounded-lg border border-sky-400/40 bg-sky-500/15 px-2.5 py-1 text-[10px] font-bold text-sky-200 hover:bg-sky-500/25">
          Open Mobile PWA (/pwa/)
        </a>
        <button type="button" disabled={props.busy} onClick={props.onForgeSamples} className="rounded-lg bg-rose-600 px-2.5 py-1 text-[10px] font-bold text-white hover:bg-rose-500 disabled:opacity-40">
          Forge 3 Sample Skills
        </button>
        <button type="button" disabled={props.busy} onClick={props.onVerifyAudit} className="rounded-lg border border-white/20 bg-slate-900/80 px-2.5 py-1 text-[10px] font-bold text-slate-200 hover:border-emerald-400/50 disabled:opacity-40">
          Verify Audit
        </button>
      </div>

      {props.statusMsg && <div className="rounded-lg border border-white/15 bg-slate-900/80 px-2.5 py-1.5 text-[10px] text-amber-200">{props.statusMsg}</div>}

      <QuarantineSection result={props.quarantineResult} busy={props.busy} onScan={props.onQuarantineScan} />
      <KgSection facts={props.kgFacts} busy={props.busy} onAdd={props.onAddKgFact} onLookup={props.onLookupKg} />
      <RagSection hits={props.ragHits} busy={props.busy} onSearch={props.onRagSearch} />
      <SkillsAuditStrip skills={props.skills} entries={props.auditEntries} />
    </section>
  );
}
