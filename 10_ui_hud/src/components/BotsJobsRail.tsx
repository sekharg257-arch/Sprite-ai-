import type { AgentJob, BotSpecItem, JobStatus } from "../types";

const BOT_ICON_GLYPHS: Record<string, string> = {
  compass: "◈",
  code: "⟨⟩",
  search: "◎",
  message: "✉",
  brain: "◇",
  shield: "⬡",
  sparkles: "✦",
};

export function resolveBotIcon(icon?: string): string {
  if (!icon) return "◈";
  const key = icon.trim().toLowerCase();
  if (BOT_ICON_GLYPHS[key]) return BOT_ICON_GLYPHS[key];
  return /^[a-z0-9_-]+$/i.test(key) ? "◈" : icon;
}

export const FALLBACK_CORE_BOTS: BotSpecItem[] = [
  { bot_id: "planner", name: "Planner", description: "Step-by-step gated plans", icon: "◈", allowed_tools: [], requires_confirm: false, memory_scope: "plan" },
  { bot_id: "coder", name: "Coder", description: "Scaffold, search & patch drafts", icon: "⟨⟩", allowed_tools: [], requires_confirm: true, memory_scope: "code" },
  { bot_id: "research", name: "Research", description: "73+ repo FTS5 search with citations", icon: "◎", allowed_tools: [], requires_confirm: false, memory_scope: "research" },
  { bot_id: "comms", name: "Comms", description: "WhatsApp Desktop & email drafts", icon: "✉", allowed_tools: [], requires_confirm: true, memory_scope: "comms" },
  { bot_id: "memory", name: "Memory", description: "Decisions, digests & recall", icon: "◇", allowed_tools: [], requires_confirm: false, memory_scope: "memory" },
  { bot_id: "guard", name: "Guard", description: "VRAM watchdog, self-heal & backup", icon: "⬡", allowed_tools: [], requires_confirm: false, memory_scope: "guard" },
  { bot_id: "creator", name: "Creator", description: "Shorts/Reels scripts & hashtags", icon: "✦", allowed_tools: [], requires_confirm: true, memory_scope: "creator" },
];

const ACTIVE_STATUSES = new Set<JobStatus>(["PENDING", "PLANNING", "EXECUTING", "TESTING", "VERIFYING", "WAITING_APPROVAL", "PAUSED"]);

export function getJobId(job: AgentJob): string {
  return job.job_id || job.id || "";
}

export function getJobProgress(job: AgentJob): number {
  if (typeof job.progress_pct === "number" && Number.isFinite(job.progress_pct)) {
    return Math.max(0, Math.min(100, Math.round(job.progress_pct)));
  }
  switch (job.status) {
    case "PENDING": return 10;
    case "PLANNING": return 25;
    case "EXECUTING": return 55;
    case "TESTING": return 75;
    case "VERIFYING": return 90;
    case "WAITING_APPROVAL": return 65;
    case "PAUSED": return 45;
    case "DONE": return 100;
    case "FAILED":
    case "CANCELLED": return 0;
  }
}

function getStatusBadgeClass(status: JobStatus): string {
  if (status === "DONE") return "border-emerald-400/40 bg-emerald-500/15 text-emerald-300";
  if (status === "FAILED" || status === "CANCELLED") return "border-rose-400/40 bg-rose-500/15 text-rose-300";
  if (status === "WAITING_APPROVAL" || status === "PAUSED") return "border-amber-400/40 bg-amber-500/15 text-amber-300";
  return "border-sky-400/40 bg-sky-500/15 text-sky-300";
}

interface BotsJobsRailProps {
  bots: BotSpecItem[];
  jobs: AgentJob[];
  activeJobId?: string | null;
  selectedBotId?: string | null;
  onSelectBot: (botId: string) => void;
  onOpenJobs: () => void;
  onCancelJob: (jobId: string) => void;
  onResumeJob: (jobId: string) => void;
}

export function BotsJobsRail({
  bots,
  jobs,
  activeJobId,
  selectedBotId,
  onSelectBot,
  onOpenJobs,
  onCancelJob,
  onResumeJob,
}: BotsJobsRailProps) {
  const displayBots = bots.length > 0 ? bots.slice(0, 7) : FALLBACK_CORE_BOTS;
  const activeJob =
    jobs.find((j) => activeJobId && getJobId(j) === activeJobId) ??
    jobs.find((j) => ACTIVE_STATUSES.has(j.status)) ??
    null;

  const progress = activeJob ? getJobProgress(activeJob) : 0;
  const jobId = activeJob ? getJobId(activeJob) : "";
  const canResume = activeJob ? activeJob.status === "PAUSED" || activeJob.status === "WAITING_APPROVAL" : false;
  const stepText = activeJob?.step ?? activeJob?.current_step ?? "";

  return (
    <div
      className="relative z-10 flex w-full max-w-2xl flex-col items-center gap-2 px-2"
      data-testid="bots-jobs-rail"
    >
      {activeJob ? (
        <div className="hud-card flex w-full items-center gap-3 rounded-xl px-3 py-1.5 text-[11px]">
          <button
            type="button"
            onClick={onOpenJobs}
            className="min-w-0 flex-1 text-left"
          >
            <div className="flex items-center gap-2">
              <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[9px] font-bold uppercase tracking-wider ${getStatusBadgeClass(activeJob.status)}`}>
                {activeJob.status}
              </span>
              <span className="truncate font-semibold text-slate-100">{activeJob.title}</span>
              <span className="hidden shrink-0 text-[9px] uppercase tracking-wider text-slate-400 sm:inline">
                {activeJob.bot_id}
              </span>
            </div>
            <div className="mt-1 flex items-center gap-2">
              <div className="h-1 flex-1 overflow-hidden rounded-full bg-slate-900/90">
                <div className="hud-bar-fill h-full rounded-full transition-all" style={{ width: `${progress}%` }} />
              </div>
              <span className="shrink-0 text-[9px] text-slate-400">{progress}%</span>
            </div>
            {stepText ? <div className="mt-0.5 truncate text-[10px] text-slate-300/80">{stepText}</div> : null}
          </button>
          <div className="flex shrink-0 items-center gap-1.5">
            {canResume && (
              <button
                type="button"
                onClick={() => onResumeJob(jobId)}
                className="rounded-lg border border-emerald-400/50 bg-emerald-500/15 px-2 py-1 text-[10px] font-bold text-emerald-200 hover:bg-emerald-500/25"
              >
                Resume
              </button>
            )}
            <button
              type="button"
              onClick={() => onCancelJob(jobId)}
              className="rounded-lg border border-rose-400/50 bg-rose-500/15 px-2 py-1 text-[10px] font-bold text-rose-200 hover:bg-rose-500/25"
            >
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <button
          type="button"
          onClick={onOpenJobs}
          className="glass-pill flex items-center gap-2 rounded-full px-3 py-0.5 text-[10px] uppercase tracking-[0.18em] text-slate-300/90 hover:text-white"
        >
          <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
          <span>Queue Idle · Concurrency 1</span>
          <span className="hud-accent-text">{jobs.length} jobs</span>
        </button>
      )}

      <div className="flex flex-wrap items-center justify-center gap-1.5" role="group" aria-label="Quick-Select Bots">
        {displayBots.map((bot) => {
          const active = selectedBotId === bot.bot_id;
          return (
            <button
              key={bot.bot_id}
              type="button"
              title={`${bot.name}: ${bot.description}${bot.requires_confirm ? " (confirm required)" : ""}`}
              onClick={() => onSelectBot(bot.bot_id)}
              className={`glass-pill flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.12em] transition ${
                active ? "border-current text-white ring-1 ring-current/40 hud-accent-text" : "text-slate-200/90 hover:text-white"
              }`}
            >
              <span aria-hidden="true" className="text-[11px] leading-none">{resolveBotIcon(bot.icon)}</span>
              <span>{bot.name.replace(/\s+Bot$/i, "")}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
