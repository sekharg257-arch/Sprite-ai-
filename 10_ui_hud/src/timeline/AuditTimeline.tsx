import type { AuditEntry } from "../types";

export function AuditTimeline({ entries }: { entries: AuditEntry[] }) {
  return (
    <section className="hud-card p-4" aria-label="Audit Timeline">
      <div className="flex items-center justify-between">
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">Audit Timeline</h3>
        <span className="text-[10px] text-slate-400">{entries.length}</span>
      </div>
      <ul className="mt-3 max-h-52 space-y-2 overflow-y-auto pr-1 text-xs">
        {entries.length === 0 && <li className="text-slate-400">No events yet.</li>}
        {entries.map((e) => (
          <li key={e.event_id} className="rounded border border-slate-800 bg-slate-950/60 p-2">
            <div className="flex items-center justify-between gap-2 text-slate-300">
              <span className="truncate font-semibold text-rose-300">{e.event_type}</span>
              <span className="shrink-0 text-[10px] text-slate-500">{e.orb_state}</span>
            </div>
            <p className="mt-1 break-words text-slate-400">{e.summary}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}
