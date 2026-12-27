import { type FormEvent, useState } from "react";

export interface RepoEngineItem {
  id: string;
  name: string;
  category: string;
  capability: string;
  status: string;
  enabled: boolean;
  present: boolean;
  module_installed: boolean;
  binary_installed: boolean;
  install_hint: string;
  license_note: string;
  watcher_running: boolean;
}

export interface EngineSummary {
  total: number;
  enabled: number;
  live_ready: number;
  searchable: number;
  needs_setup: number;
  isolated: number;
}

interface RepoEnginesPanelProps {
  engines: RepoEngineItem[];
  summary: EngineSummary | null;
  statusMsg: string;
  onToggle: (repo: string, enabled: boolean) => void;
  onProbe: (repo: string) => void;
  onSearchFiles: (repo: string, query: string) => void;
}

const STATUS_BADGE: Record<string, { label: string; cls: string }> = {
  live_ready: { label: "LIVE READY", cls: "bg-emerald-500/20 text-emerald-300" },
  active_builtin: { label: "BUILT-IN", cls: "bg-sky-500/20 text-sky-300" },
  searchable: { label: "SEARCHABLE", cls: "bg-slate-700/80 text-slate-200" },
  needs_install: { label: "NEEDS PKG", cls: "bg-amber-500/20 text-amber-300" },
  needs_binary: { label: "NEEDS BIN", cls: "bg-amber-500/20 text-amber-300" },
  python_mismatch: { label: "NEEDS PY 3.14", cls: "bg-orange-500/20 text-orange-300" },
  needs_gpu_24gb: { label: "24GB GPU", cls: "bg-purple-500/20 text-purple-300" },
  license_isolated: { label: "ISOLATED", cls: "bg-rose-500/20 text-rose-300" },
};

type EngineFilter = "all" | "live" | "setup" | "searchable";

export function RepoEnginesPanel({
  engines,
  summary,
  statusMsg,
  onToggle,
  onProbe,
  onSearchFiles,
}: RepoEnginesPanelProps) {
  const [filter, setFilter] = useState<EngineFilter>("all");
  const [searchRepo, setSearchRepo] = useState("");
  const [searchQuery, setSearchQuery] = useState("");

  const filtered = engines.filter((e) => {
    if (filter === "live") return e.status === "live_ready" || e.status === "active_builtin";
    if (filter === "setup") {
      return ["needs_install", "needs_binary", "python_mismatch", "needs_gpu_24gb", "license_isolated"].includes(e.status);
    }
    if (filter === "searchable") return e.status === "searchable";
    return true;
  });

  const handleSearch = (ev: FormEvent) => {
    ev.preventDefault();
    const q = searchQuery.trim();
    const target = searchRepo || engines[0]?.name || "";
    if (!target || !q) return;
    onSearchFiles(target, q);
  };

  return (
    <section className="hud-card p-4" aria-label="Real Repo Engines and ON/OFF Switches">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">Live Engines</h3>
        {summary && (
          <span className="text-[10px] text-emerald-300">
            {summary.live_ready} live · {summary.searchable} searchable · {summary.needs_setup} setup · {summary.isolated} isolated
          </span>
        )}
      </div>

      <div className="mt-2.5 grid grid-cols-4 gap-1" role="group" aria-label="Engine Filter">
        {(
          [
            ["all", `All (${engines.length})`],
            ["live", `Live (${summary?.live_ready ?? 0})`],
            ["searchable", `Files (${summary?.searchable ?? 0})`],
            ["setup", `Setup (${(summary?.needs_setup ?? 0) + (summary?.isolated ?? 0)})`],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            aria-pressed={filter === id}
            onClick={() => setFilter(id)}
            className={`rounded px-1.5 py-1 text-[10px] font-semibold transition ${
              filter === id
                ? "bg-rose-600 text-white"
                : "border border-slate-700 bg-slate-900 text-slate-300 hover:border-sky-400/50"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      <form onSubmit={handleSearch} className="mt-2.5 flex gap-1.5">
        <select
          aria-label="Search Target Repo"
          value={searchRepo || engines[0]?.name || ""}
          onChange={(e) => setSearchRepo(e.target.value)}
          className="max-w-[42%] rounded border border-slate-700 bg-slate-950 px-1.5 py-1 text-[10px] text-slate-200"
        >
          {engines.map((e) => (
            <option key={e.id} value={e.name}>
              {e.name}
            </option>
          ))}
        </select>
        <input
          type="text"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          placeholder="Search real repo code/docs..."
          className="min-w-0 flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-100 placeholder-slate-500"
        />
        <button
          type="submit"
          disabled={!searchQuery.trim()}
          className="shrink-0 rounded bg-sky-600 px-2.5 py-1 text-[10px] font-bold text-white hover:bg-sky-500 disabled:opacity-40"
        >
          Find
        </button>
      </form>

      {statusMsg && <p className="mt-2 whitespace-pre-wrap break-words rounded border border-slate-800 bg-slate-950/80 p-2 text-[10px] text-amber-300">{statusMsg}</p>}

      <ul className="mt-3 max-h-64 space-y-2 overflow-y-auto pr-1 text-xs">
        {filtered.map((eng) => {
          const badge = STATUS_BADGE[eng.status] ?? STATUS_BADGE.searchable;
          return (
            <li key={eng.id} className="rounded border border-slate-800 bg-slate-950/65 p-2">
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-1.5">
                  <span className="truncate font-semibold text-slate-100">{eng.name}</span>
                  <span className={`shrink-0 rounded px-1.5 py-0.5 text-[9px] font-bold ${badge.cls}`}>
                    {badge.label}
                  </span>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <button
                    type="button"
                    onClick={() => onProbe(eng.name)}
                    className="rounded border border-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-sky-400"
                  >
                    Test
                  </button>
                  <button
                    type="button"
                    aria-pressed={eng.enabled}
                    aria-label={`Toggle ${eng.name}`}
                    disabled={eng.status === "license_isolated"}
                    onClick={() => onToggle(eng.name, !eng.enabled)}
                    className={`rounded px-2 py-0.5 text-[10px] font-bold disabled:opacity-40 ${
                      eng.enabled ? "bg-emerald-500 text-slate-950" : "border border-slate-600 text-slate-300"
                    }`}
                  >
                    {eng.enabled ? "ON" : "OFF"}
                  </button>
                </div>
              </div>
              <p className="mt-1 text-[10px] leading-snug text-slate-300">{eng.capability}</p>
              {eng.install_hint && eng.status !== "active_builtin" && (
                <p className="mt-0.5 text-[9px] text-slate-500">{eng.install_hint}</p>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
