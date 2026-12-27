import { type FormEvent, useState } from "react";

export interface SelfDevDraft {
  draft_id: string;
  path: string;
  summary: string;
  diff: string;
  created_at: string;
}

export interface SelfDevRecord {
  draft_id: string;
  path: string;
  summary: string;
  status: string;
  applied_at: string;
  rolled_back: boolean;
  checks?: Array<{ cmd: string; ok: boolean; output: string }>;
}

interface SelfDevPanelProps {
  files: string[];
  pendingDraft: SelfDevDraft | null;
  history: SelfDevRecord[];
  busy: boolean;
  statusMsg: string;
  onDraft: (path: string, goal: string) => void;
  onApply: (draftId: string) => void;
  onDiscard: () => void;
  onRollback: (draftId: string) => void;
}

export function SelfDevPanel({
  files,
  pendingDraft,
  history,
  busy,
  statusMsg,
  onDraft,
  onApply,
  onDiscard,
  onRollback,
}: SelfDevPanelProps) {
  const [selectedFile, setSelectedFile] = useState("");
  const [goal, setGoal] = useState("");

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const target = selectedFile || files[0] || "";
    const trimmed = goal.trim();
    if (!target || !trimmed || busy) return;
    onDraft(target, trimmed);
  };

  return (
    <section className="hud-card p-4" aria-label="Self-Dev Autonomous Editor">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">Self-Dev Agent</h3>
        <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[9px] font-semibold text-emerald-300">
          BACKUP + AUTO-VERIFY
        </span>
      </div>
      <p className="mt-1 text-[10px] text-slate-400">
        Type a short edit instruction for the selected file (do not paste unrelated text). Drafts a diff, asks approval, runs ruff/mypy/build, and auto-rolls back on failure.
      </p>

      <form onSubmit={handleSubmit} className="mt-2.5 flex flex-col gap-2">
        <select
          aria-label="Target Project File"
          value={selectedFile || files[0] || ""}
          onChange={(e) => setSelectedFile(e.target.value)}
          className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-[11px] text-slate-200"
        >
          {files.length === 0 && <option value="">Loading editable files...</option>}
          {files.map((f) => (
            <option key={f} value={f}>
              {f}
            </option>
          ))}
        </select>
        <div className="flex gap-1.5">
          <input
            type="text"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            placeholder="Describe edit goal (e.g. add a new quick action button)..."
            className="min-w-0 flex-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-[11px] text-slate-100 placeholder-slate-500 focus:border-rose-500 focus:outline-none"
          />
          <button
            type="submit"
            disabled={busy || !goal.trim() || files.length === 0}
            className="shrink-0 rounded bg-rose-600 px-3 py-1.5 text-[11px] font-bold text-white hover:bg-rose-500 disabled:opacity-40"
          >
            {busy ? "..." : "Draft"}
          </button>
        </div>
      </form>

      {statusMsg && (
        <p className="mt-2 whitespace-pre-wrap break-words rounded border border-slate-800 bg-slate-950/80 p-2 text-[10px] text-amber-300">
          {statusMsg}
        </p>
      )}

      {pendingDraft && (
        <div className="mt-3 rounded-lg border border-amber-400/50 bg-slate-950/90 p-2.5">
          <div className="flex items-center justify-between gap-2 text-[11px]">
            <span className="truncate font-bold text-amber-300">Diff: {pendingDraft.path}</span>
            <span className="text-[9px] text-slate-400">{pendingDraft.draft_id}</span>
          </div>
          <p className="mt-0.5 text-[10px] text-slate-300">{pendingDraft.summary}</p>
          <pre className="mt-2 max-h-40 overflow-auto rounded bg-slate-900 p-2 font-mono text-[10px] leading-relaxed text-emerald-200">
            {pendingDraft.diff}
          </pre>
          <div className="mt-2 flex gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => onApply(pendingDraft.draft_id)}
              className="flex-1 rounded bg-emerald-500 px-2 py-1 text-[11px] font-bold text-slate-950 hover:bg-emerald-400 disabled:opacity-40"
            >
              Approve & Verify
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={onDiscard}
              className="rounded border border-slate-600 px-3 py-1 text-[11px] text-slate-300 hover:border-rose-400"
            >
              Discard
            </button>
          </div>
        </div>
      )}

      <ul className="mt-3 max-h-40 space-y-1.5 overflow-y-auto pr-1 text-[10px]">
        {history.length === 0 && <li className="text-slate-500">No edits applied yet.</li>}
        {history.map((rec) => (
          <li key={rec.draft_id} className="rounded border border-slate-800 bg-slate-950/60 p-2">
            <div className="flex items-center justify-between gap-2">
              <span className="truncate font-semibold text-slate-200">{rec.path}</span>
              <div className="flex shrink-0 items-center gap-1.5">
                <span
                  className={`rounded px-1.5 py-0.5 text-[9px] font-bold ${
                    rec.status === "applied_verified"
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "bg-amber-500/20 text-amber-300"
                  }`}
                >
                  {rec.status}
                </span>
                {!rec.rolled_back && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => onRollback(rec.draft_id)}
                    className="rounded border border-slate-600 px-1.5 py-0.5 text-[9px] text-slate-300 hover:border-rose-400"
                  >
                    Undo
                  </button>
                )}
              </div>
            </div>
            <p className="mt-0.5 text-slate-400">{rec.summary}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}
