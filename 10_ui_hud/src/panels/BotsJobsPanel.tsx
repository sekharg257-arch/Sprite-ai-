import { type FormEvent, useState } from "react";
import { FALLBACK_CORE_BOTS, getJobId, getJobProgress, resolveBotIcon } from "../components/BotsJobsRail";
import type { AgentJob, BotSpecItem, JobStatus } from "../types";

function jobTone(status: JobStatus): string {
  if (status === "DONE") return "bg-emerald-500/20 text-emerald-300 border-emerald-400/40";
  if (status === "FAILED" || status === "CANCELLED") return "bg-rose-500/20 text-rose-300 border-rose-400/40";
  if (status === "PAUSED" || status === "WAITING_APPROVAL") return "bg-amber-500/20 text-amber-300 border-amber-400/40";
  return "bg-sky-500/20 text-sky-300 border-sky-400/40";
}

interface BotsPanelProps {
  bots: BotSpecItem[];
  busy?: boolean;
  statusMsg?: string;
  selectedBotId?: string | null;
  onSelectBot?: (botId: string) => void;
  onRunBot?: (botId: string, prompt: string) => void;
}

export function BotsPanel({
  bots,
  busy = false,
  statusMsg = "",
  selectedBotId,
  onSelectBot,
  onRunBot,
}: BotsPanelProps) {
  const [promptDrafts, setPromptDrafts] = useState<Record<string, string>>({});
  const list = bots.length > 0 ? bots : FALLBACK_CORE_BOTS;
  const offlineFallback = bots.length === 0;

  return (
    <section className="hud-card space-y-3 p-4 text-xs text-slate-200" aria-label="Specialized Bots">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">Specialized Bots ({list.length})</h3>
          <p className="mt-0.5 text-[10px] text-slate-400">
            Zero extra VRAM — shared brain spine with strict tool allowlists.
          </p>
        </div>
        {offlineFallback && (
          <span className="rounded-full border border-amber-400/40 bg-amber-500/10 px-2 py-0.5 text-[9px] font-bold text-amber-200">
            Preview
          </span>
        )}
      </div>

      {statusMsg && (
        <div className="rounded-lg border border-sky-400/30 bg-slate-950/70 px-2.5 py-1.5 text-[11px] text-sky-100">
          {statusMsg}
        </div>
      )}

      <ul className="space-y-2.5">
        {list.map((bot) => {
          const isSelected = selectedBotId === bot.bot_id;
          const draft = promptDrafts[bot.bot_id] ?? "";
          return (
            <li
              key={bot.bot_id}
              className={`rounded-xl border p-2.5 transition ${
                isSelected ? "border-sky-400/60 bg-slate-900/80" : "border-slate-800 bg-slate-950/60"
              }`}
            >
              <div className="flex items-start justify-between gap-2">
                <button type="button" onClick={() => onSelectBot?.(bot.bot_id)} className="text-left">
                  <div className="flex items-center gap-1.5">
                    <span aria-hidden="true">{resolveBotIcon(bot.icon)}</span>
                    <span className="font-bold text-slate-100">{bot.name}</span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[9px] text-slate-300">{bot.memory_scope}</span>
                  </div>
                  <p className="mt-0.5 text-[10px] text-slate-400">{bot.description}</p>
                </button>
                <span
                  className={`shrink-0 rounded-full border px-1.5 py-0.5 text-[9px] font-bold uppercase ${
                    bot.requires_confirm
                      ? "border-amber-400/40 bg-amber-500/10 text-amber-200"
                      : "border-emerald-400/40 bg-emerald-500/10 text-emerald-200"
                  }`}
                >
                  {bot.requires_confirm ? "HITL" : "Auto"}
                </span>
              </div>

              {bot.allowed_tools.length > 0 && (
                <div className="mt-1.5 flex flex-wrap gap-1">
                  {bot.allowed_tools.slice(0, 6).map((t) => (
                    <span key={t} className="rounded border border-slate-800 bg-slate-900/80 px-1.5 py-0.5 text-[9px] text-slate-300">
                      {t}
                    </span>
                  ))}
                </div>
              )}

              <div className="mt-2 flex items-center gap-1.5">
                <input
                  type="text"
                  value={draft}
                  onChange={(e) => setPromptDrafts((prev) => ({ ...prev, [bot.bot_id]: e.target.value }))}
                  placeholder={`Task for ${bot.name}...`}
                  className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100"
                />
                <button
                  type="button"
                  disabled={busy || !onRunBot || !draft.trim()}
                  onClick={() => {
                    onRunBot?.(bot.bot_id, draft.trim());
                    setPromptDrafts((prev) => ({ ...prev, [bot.bot_id]: "" }));
                  }}
                  className="rounded-lg bg-sky-600 px-2.5 py-1 text-[10px] font-bold text-white hover:bg-sky-500 disabled:opacity-40"
                >
                  Run
                </button>
              </div>
              <div className="mt-1 flex justify-between text-[9px] text-slate-500">
                <span>Runs: {bot.runs_count ?? 0}</span>
                <span>{bot.last_used_at ? bot.last_used_at.slice(0, 10) : "Never used"}</span>
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

interface JobsPanelProps {
  jobs: AgentJob[];
  bots?: BotSpecItem[];
  busy?: boolean;
  statusMsg?: string;
  onCreateJob?: (payload: { title: string; goal: string; bot_id: string }) => void;
  onCancelJob?: (jobId: string) => void;
  onResumeJob?: (jobId: string) => void;
}

export function JobsPanel({
  jobs,
  bots = [],
  busy = false,
  statusMsg = "",
  onCreateJob,
  onCancelJob,
  onResumeJob,
}: JobsPanelProps) {
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [botId, setBotId] = useState("planner");
  const botChoices = bots.length > 0 ? bots : FALLBACK_CORE_BOTS;

  const submitJob = (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim() || !goal.trim() || !onCreateJob) return;
    onCreateJob({ title: title.trim(), goal: goal.trim(), bot_id: botId });
    setTitle("");
    setGoal("");
  };

  return (
    <section className="hud-card space-y-3 p-4 text-xs text-slate-200" aria-label="Agent Jobs Queue">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">Agent Jobs ({jobs.length})</h3>
          <p className="mt-0.5 text-[10px] text-slate-400">
            Strict concurrency = 1 (RAM/VRAM guard) · Verification required before DONE.
          </p>
        </div>
      </div>

      <form onSubmit={submitJob} className="space-y-1.5 rounded-xl border border-slate-800 bg-slate-950/60 p-2.5">
        <div className="flex gap-1.5">
          <input
            type="text"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Job title"
            className="min-w-0 flex-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100"
          />
          <select
            aria-label="Job Bot"
            value={botId}
            onChange={(e) => setBotId(e.target.value)}
            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-1 text-[11px] text-slate-100"
          >
            {botChoices.map((b) => (
              <option key={b.bot_id} value={b.bot_id}>{b.name}</option>
            ))}
          </select>
        </div>
        <div className="flex gap-1.5">
          <input
            type="text"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            placeholder="Goal description..."
            className="min-w-0 flex-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100"
          />
          <button
            type="submit"
            disabled={busy || !onCreateJob || !title.trim() || !goal.trim()}
            className="rounded bg-rose-600 px-2.5 py-1 text-[10px] font-bold text-white hover:bg-rose-500 disabled:opacity-40"
          >
            Enqueue
          </button>
        </div>
      </form>

      {statusMsg && (
        <div className="rounded-lg border border-rose-400/25 bg-slate-950/70 px-2.5 py-1.5 text-[11px] text-rose-100">
          {statusMsg}
        </div>
      )}

      <ul className="max-h-72 space-y-2 overflow-y-auto pr-1">
        {jobs.length === 0 && <li className="text-[11px] text-slate-400">No queued or recent jobs yet.</li>}
        {jobs.map((job) => {
          const id = getJobId(job);
          const pct = getJobProgress(job);
          const step = job.step ?? job.current_step ?? "";
          const canCancel = job.status !== "DONE" && job.status !== "CANCELLED" && job.status !== "FAILED";
          const canResume = job.status === "PAUSED" || job.status === "WAITING_APPROVAL" || job.status === "FAILED";
          return (
            <li key={id} className="rounded-xl border border-slate-800 bg-slate-950/60 p-2.5">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <span className={`rounded-full border px-1.5 py-0.5 text-[9px] font-bold uppercase ${jobTone(job.status)}`}>
                      {job.status}
                    </span>
                    <span className="truncate font-semibold text-slate-100">{job.title}</span>
                  </div>
                  <p className="mt-0.5 break-words text-[10px] text-slate-400">{job.goal}</p>
                </div>
                <span className="shrink-0 text-[9px] uppercase text-slate-400">{job.bot_id}</span>
              </div>
              <div className="mt-1.5 flex items-center gap-2">
                <div className="h-1 flex-1 overflow-hidden rounded-full bg-slate-800">
                  <div className="hud-bar-fill h-full rounded-full" style={{ width: `${pct}%` }} />
                </div>
                <span className="text-[9px] text-slate-400">{pct}%</span>
              </div>
              {step ? <div className="mt-1 text-[10px] text-slate-300">Step: {step}</div> : null}
              {job.verification_log ? (
                <div className="mt-1 rounded border border-emerald-500/20 bg-emerald-950/30 px-2 py-0.5 text-[9px] text-emerald-200">
                  {job.tests_passed ? "Verified" : "Check log"}: {job.verification_log.slice(0, 140)}
                </div>
              ) : null}
              {job.error ? <div className="mt-1 text-[10px] text-rose-300">{job.error}</div> : null}
              <div className="mt-2 flex items-center gap-1.5">
                {canResume && onResumeJob && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => onResumeJob(id)}
                    className="rounded border border-emerald-400/40 bg-emerald-500/15 px-2 py-0.5 text-[10px] font-bold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-40"
                  >
                    Resume
                  </button>
                )}
                {canCancel && onCancelJob && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => onCancelJob(id)}
                    className="rounded border border-rose-400/40 bg-rose-500/15 px-2 py-0.5 text-[10px] font-bold text-rose-200 hover:bg-rose-500/25 disabled:opacity-40"
                  >
                    Cancel
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
