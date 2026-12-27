import type { SkillSummary } from "../types";

export function SkillDrawer({ skills }: { skills: SkillSummary[] }) {
  return (
    <section className="hud-card p-4" aria-label="Progressive Skill Drawer">
      <div className="flex items-center justify-between">
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">Skills (Tier-0 Index)</h3>
        <span className="text-[10px] text-slate-400">{skills.length}</span>
      </div>
      <ul className="mt-3 max-h-48 space-y-2 overflow-y-auto pr-1 text-xs">
        {skills.length === 0 && <li className="text-slate-400">No indexed skills loaded.</li>}
        {skills.map((s) => (
          <li key={s.skill_id} className="rounded border border-slate-800 bg-slate-950/60 p-2">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate font-semibold text-slate-100">{s.name}</span>
              <span className="shrink-0 rounded bg-sky-500/15 px-1.5 py-0.5 text-[10px] text-sky-300">
                {s.domain}
              </span>
            </div>
            <p className="mt-1 text-slate-400">{s.trigger}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}
