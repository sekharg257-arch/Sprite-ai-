import { type FormEvent, useState } from "react";

export type RepoUsageMode = "all" | "smart" | "pinned" | "off";

export interface IngestedRepo {
  owner: string;
  repo: string;
  repo_key?: string;
  url: string;
  sha: string;
  action: string;
  license: string;
  copyleft_warning: boolean;
  stack: string[];
  updated_at: string;
}

const REPO_MODES: Array<{ id: RepoUsageMode; label: string }> = [
  { id: "all", label: "All Always" },
  { id: "smart", label: "Smart FTS" },
  { id: "pinned", label: "Pinned" },
  { id: "off", label: "Off" },
];

const CTX_OPTIONS = [
  { value: 2048, label: "2048 (Low RAM)" },
  { value: 4096, label: "4096 (Balanced)" },
  { value: 8192, label: "8192 (Max)" },
];

interface RepoUpdatePanelProps {
  repos: IngestedRepo[];
  busy: boolean;
  statusMsg: string;
  repoMode: RepoUsageMode;
  maxActiveSkills: number;
  numCtx: number;
  pinnedRepos: string[];
  onIngest: (url: string) => void;
  onUpdateAll: () => void;
  onChangeMode: (mode: RepoUsageMode) => void;
  onChangeMaxSkills: (n: number) => void;
  onChangeNumCtx: (ctx: number) => void;
  onTogglePin: (repoName: string, pinned: boolean) => void;
}

export function RepoUpdatePanel({
  repos,
  busy,
  statusMsg,
  repoMode,
  maxActiveSkills,
  numCtx,
  pinnedRepos,
  onIngest,
  onUpdateAll,
  onChangeMode,
  onChangeMaxSkills,
  onChangeNumCtx,
  onTogglePin,
}: RepoUpdatePanelProps) {
  const [url, setUrl] = useState("");
  const pinnedSet = new Set(pinnedRepos.map((p) => p.toLowerCase()));

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const trimmed = url.trim();
    if (!trimmed || busy) return;
    onIngest(trimmed);
    setUrl("");
  };

  const modeSummary =
    repoMode === "all"
      ? `Using ${repos.length}/${repos.length} repos (compact catalog + up to ${maxActiveSkills} deep)`
      : repoMode === "smart"
        ? `Smart FTS matching (up to ${maxActiveSkills} deep excerpts)`
        : repoMode === "pinned"
          ? `Pinned only (${pinnedSet.size} repo${pinnedSet.size === 1 ? "" : "s"})`
          : "Repo injection turned off";

  return (
    <section className="hud-card p-4" aria-label="GitHub Repo Ingest and Self-Update">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">Repos & Self-Update</h3>
        <button
          type="button"
          disabled={busy || repos.length === 0}
          onClick={onUpdateAll}
          className="rounded border border-emerald-400/50 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-semibold text-emerald-300 hover:bg-emerald-500/20 disabled:opacity-40"
        >
          Update All
        </button>
      </div>

      <div className="mt-3 rounded-lg border border-sky-500/20 bg-slate-950/70 p-2.5 text-[11px]">
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <span className="font-semibold text-slate-200">Repo Usage Mode</span>
          <span className="text-[10px] text-emerald-300">{modeSummary}</span>
        </div>
        <div className="mt-2 grid grid-cols-4 gap-1" role="group" aria-label="Repo Usage Mode">
          {REPO_MODES.map((m) => (
            <button
              key={m.id}
              type="button"
              aria-pressed={repoMode === m.id}
              onClick={() => onChangeMode(m.id)}
              className={`rounded px-1.5 py-1 text-[10px] font-semibold transition ${
                repoMode === m.id
                  ? "bg-rose-600 text-white"
                  : "border border-slate-700 bg-slate-900 text-slate-300 hover:border-sky-400/50"
              }`}
            >
              {m.label}
            </button>
          ))}
        </div>
        <div className="mt-2.5 flex flex-wrap items-center gap-3">
          <label className="flex flex-1 items-center gap-2 text-[10px] text-slate-300">
            <span className="shrink-0">Deep Skills: {maxActiveSkills}</span>
            <input
              type="range"
              min={1}
              max={32}
              value={maxActiveSkills}
              aria-label="Max Deep Skills"
              onChange={(e) => onChangeMaxSkills(Number(e.target.value))}
              className="w-full accent-rose-500"
            />
          </label>
          <select
            aria-label="Ollama Context Window"
            value={numCtx}
            onChange={(e) => onChangeNumCtx(Number(e.target.value))}
            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-[10px] text-slate-200"
          >
            {CTX_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      <form onSubmit={handleSubmit} className="mt-3 flex gap-2">
        <input
          type="url"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://github.com/owner/repo.git"
          className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950/90 px-2.5 py-1.5 text-xs text-slate-100 placeholder-slate-500 focus:border-rose-500 focus:outline-none"
        />
        <button
          type="submit"
          disabled={busy || !url.trim()}
          className="shrink-0 rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-rose-500 disabled:opacity-40"
        >
          {busy ? "..." : "Add"}
        </button>
      </form>

      {statusMsg && <p className="mt-2 text-[11px] text-amber-300">{statusMsg}</p>}

      <ul className="mt-3 max-h-56 space-y-2 overflow-y-auto pr-1 text-xs">
        {repos.length === 0 && (
          <li className="text-slate-400">Paste any GitHub repo URL above to clone, license-check, and index it safely.</li>
        )}
        {repos.map((r) => {
          const isPinned = pinnedSet.has(r.repo.toLowerCase());
          return (
            <li key={`${r.repo_key ?? r.owner}/${r.repo}`} className="rounded border border-slate-800 bg-slate-950/60 p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate font-semibold text-slate-100">
                  {r.owner}/{r.repo}
                </span>
                <div className="flex shrink-0 items-center gap-1.5">
                  <button
                    type="button"
                    aria-pressed={isPinned}
                    onClick={() => onTogglePin(r.repo, !isPinned)}
                    className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                      isPinned
                        ? "bg-sky-500 text-slate-950"
                        : "border border-slate-700 text-slate-400 hover:border-sky-400 hover:text-sky-200"
                    }`}
                  >
                    {isPinned ? "Pinned" : "Pin"}
                  </button>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] ${
                      r.copyleft_warning ? "bg-amber-500/20 text-amber-300" : "bg-emerald-500/15 text-emerald-300"
                    }`}
                  >
                    {r.license}
                  </span>
                </div>
              </div>
              <p className="mt-1 text-[10px] text-slate-400">
                {r.sha} · {r.stack.join(", ")} · {r.action}
              </p>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
