import type { MemoryFact } from "../types";

export function MemoryInspector({ facts }: { facts: MemoryFact[] }) {
  return (
    <section className="hud-card p-4" aria-label="Memory Inspector">
      <div className="flex items-center justify-between">
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">Memory (Redacted)</h3>
        <span className="text-[10px] text-slate-400">{facts.length}</span>
      </div>
      <ul className="mt-3 max-h-48 space-y-2 overflow-y-auto pr-1 text-xs">
        {facts.length === 0 && <li className="text-slate-400">No semantic facts stored.</li>}
        {facts.map((f) => (
          <li key={f.id} className="rounded border border-slate-800 bg-slate-950/60 p-2">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate font-semibold text-slate-100">
                {f.category}.{f.key}
              </span>
              <span className="shrink-0 text-[10px] text-emerald-300">{f.source_trust}</span>
            </div>
            <p className="mt-1 break-words text-slate-300">{f.value}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}
