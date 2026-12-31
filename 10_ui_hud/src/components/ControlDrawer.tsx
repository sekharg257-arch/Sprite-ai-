import type { SelfHealConfigPatch, SelfHealStatus, useCoreConnection } from "../hooks/useCoreConnection";
import { BotsPanel, JobsPanel } from "../panels/BotsJobsPanel";
import { type ApiKeyStatus, type HudTheme, KeysThemePanel } from "../panels/KeysThemePanel";
import { type EngineSummary, type RepoEngineItem, RepoEnginesPanel } from "../panels/RepoEnginesPanel";
import { type IngestedRepo, type RepoUsageMode, RepoUpdatePanel } from "../panels/RepoUpdatePanel";
import { type SelfDevDraft, SelfDevPanel, type SelfDevRecord } from "../panels/SelfDevPanel";
import { WinAiSecurityPanel } from "../panels/WinAiSecurityPanel";
import { AuditTimeline } from "../timeline/AuditTimeline";
import { MemoryInspector } from "../timeline/MemoryInspector";
import { SkillDrawer } from "../timeline/SkillDrawer";
import type {
  AgentJob,
  AuditEntry,
  BackupCreateResult,
  BackupEntry,
  BotSpecItem,
  MemoryDecision,
  MemoryEpisode,
  MemoryFact,
  SkillSummary,
  WinAiAuditEntry,
  WinAiKgFact,
  WinAiQuarantineResult,
  WinAiRagHit,
  WinAiSkill,
  WinAiStatus,
} from "../types";

export type DrawerTab =
  | "engines"
  | "bots"
  | "jobs"
  | "selfdev"
  | "skills"
  | "memory"
  | "repos"
  | "selfheal"
  | "zerotrust"
  | "keys"
  | "audit";

export interface ControlDrawerProps {
  open: boolean;
  activeTab: DrawerTab;
  onSelectTab: (tab: DrawerTab) => void;
  onClose: () => void;
  engines: RepoEngineItem[];
  engineSummary: EngineSummary | null;
  engineMsg: string;
  onToggleEngine: (repo: string, enabled: boolean) => void;
  onProbeEngine: (repo: string) => void;
  onSearchEngineFiles: (repo: string, query: string) => void;
  bots?: BotSpecItem[];
  botsBusy?: boolean;
  botsMsg?: string;
  selectedBotId?: string | null;
  onSelectBot?: (botId: string) => void;
  onRunBot?: (botId: string, prompt: string) => void;
  jobs?: AgentJob[];
  jobsBusy?: boolean;
  jobsMsg?: string;
  onCreateJob?: (payload: { title: string; goal: string; bot_id: string }) => void;
  onCancelJob?: (jobId: string) => void;
  onResumeJob?: (jobId: string) => void;
  selfDevFiles: string[];
  selfDevDraft: SelfDevDraft | null;
  selfDevHistory: SelfDevRecord[];
  selfDevBusy: boolean;
  selfDevMsg: string;
  onSelfDevDraft: (path: string, goal: string) => void;
  onSelfDevApply: (draftId: string) => void;
  onSelfDevDiscard: () => void;
  onSelfDevRollback: (draftId: string) => void;
  skills: SkillSummary[];
  facts: MemoryFact[];
  decisions?: MemoryDecision[];
  episodes?: MemoryEpisode[];
  memoryMsg?: string;
  onSearchDecisions?: (query: string) => void;
  onLogDecision?: (payload: { topic: string; decision: string; rationale?: string; tags?: string }) => void;
  onRefreshEpisodes?: (days?: number) => void;
  repos: IngestedRepo[];
  repoBusy: boolean;
  repoMsg: string;
  repoMode: RepoUsageMode;
  maxActiveSkills: number;
  numCtx: number;
  pinnedRepos: string[];
  onIngestRepo: (url: string) => void;
  onUpdateAllRepos: () => void;
  onChangeRepoMode: (mode: RepoUsageMode) => void;
  onChangeMaxSkills: (n: number) => void;
  onChangeNumCtx: (ctx: number) => void;
  onTogglePin: (name: string, pinned: boolean) => void;
  selfHealStatus: SelfHealStatus | null;
  selfHealBusy: boolean;
  selfHealMsg: string;
  onUpdateSelfHealConfig: (patch: SelfHealConfigPatch) => void;
  onRunSelfHealDiagnose: () => void;
  apiKeys: ApiKeyStatus[];
  activeModel?: string;
  backups?: BackupEntry[];
  lastBackup?: BackupCreateResult | null;
  backupBusy?: boolean;
  backupMsg?: string;
  onCreateBackup?: () => void;
  theme: HudTheme;
  onThemeChange: (theme: HudTheme) => void;
  onSaveKey: (name: string, value: string) => void;
  onDeleteKey: (name: string) => void;
  audit: AuditEntry[];
  winAiStatus?: WinAiStatus | null;
  winAiAudit?: WinAiAuditEntry[];
  winAiAuditOk?: boolean | null;
  winAiSkills?: WinAiSkill[];
  winAiKgFacts?: WinAiKgFact[];
  winAiRagHits?: WinAiRagHit[];
  winAiQuarantine?: WinAiQuarantineResult | null;
  winAiBusy?: boolean;
  winAiMsg?: string;
  onVerifyWinAiAudit?: () => void;
  onForgeWinAiSamples?: () => void;
  onWinAiQuarantineScan?: (sourceKind: string, text: string) => void;
  onAddWinAiKgFact?: (payload: { subject: string; predicate: string; object: string; valid_from?: string }) => void;
  onLookupWinAiKg?: (subject: string, validAt: string) => void;
  onWinAiRagSearch?: (query: string) => void;
}

function SelfHealCard({
  status,
  busy,
  statusMsg,
  onUpdateConfig,
  onDiagnose,
}: {
  status: SelfHealStatus | null;
  busy: boolean;
  statusMsg: string;
  onUpdateConfig: (patch: SelfHealConfigPatch) => void;
  onDiagnose: () => void;
}) {
  const autoRuntime = Boolean(status?.auto_runtime_heal);
  const autoPatch = Boolean(status?.auto_apply_code_patches);
  const visionDiag = Boolean(status?.vision_diagnostics);
  const breakers = status?.active_circuit_breakers ?? 0;
  const incidents = status?.incidents_logged ?? 0;

  return (
    <section className="space-y-3 rounded-2xl border border-rose-500/25 bg-slate-950/60 p-3.5 text-xs text-slate-200">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-[11px] font-bold uppercase tracking-[0.2em] text-rose-300">Self-Heal Monitor</h3>
          <p className="mt-0.5 text-[10px] text-slate-400">
            Bounded runtime recovery &amp; verified code patches
          </p>
        </div>
        <span
          className={`rounded-full border px-2 py-0.5 text-[10px] font-bold uppercase tracking-wider ${
            breakers > 0
              ? "border-amber-400/50 bg-amber-500/15 text-amber-300"
              : "border-emerald-400/40 bg-emerald-500/10 text-emerald-300"
          }`}
        >
          {breakers > 0 ? `${breakers} Breaker` : "Healthy"}
        </span>
      </div>

      <div className="grid grid-cols-2 gap-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-2.5">
          <div className="text-[9px] uppercase tracking-[0.18em] text-slate-400">Circuit Breakers</div>
          <div className="mt-1 text-lg font-bold text-slate-100" data-testid="self-heal-breakers">
            {breakers}
          </div>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-2.5">
          <div className="text-[9px] uppercase tracking-[0.18em] text-slate-400">Incidents Logged</div>
          <div className="mt-1 text-lg font-bold text-slate-100" data-testid="self-heal-incidents">
            {incidents}
          </div>
        </div>
      </div>

      <div className="space-y-2 rounded-xl border border-slate-800/90 bg-slate-900/40 p-2.5">
        <div className="flex items-center justify-between">
          <div>
            <div className="text-[11px] font-semibold text-slate-100">Auto Runtime Heal</div>
            <div className="text-[10px] text-slate-400">auto_runtime_heal · Tier-A silent recovery</div>
          </div>
          <button
            type="button"
            role="switch"
            aria-label="Toggle Auto Runtime Heal"
            aria-checked={autoRuntime}
            disabled={busy || !status}
            onClick={() => onUpdateConfig({ auto_runtime_heal: !autoRuntime })}
            className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold uppercase transition disabled:opacity-40 ${
              autoRuntime ? "bg-emerald-500 text-slate-950" : "border border-slate-700 bg-slate-950 text-slate-300"
            }`}
          >
            {autoRuntime ? "ON" : "OFF"}
          </button>
        </div>

        <div className="flex items-center justify-between border-t border-slate-800 pt-2">
          <div>
            <div className="text-[11px] font-semibold text-slate-100">Auto-Apply Code Patches</div>
            <div className="text-[10px] text-slate-400">auto_apply_code_patches · Tier-B auto-apply</div>
          </div>
          <button
            type="button"
            role="switch"
            aria-label="Toggle Auto-Apply Code Patches"
            aria-checked={autoPatch}
            disabled={busy || !status}
            onClick={() => onUpdateConfig({ auto_apply_code_patches: !autoPatch })}
            className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold uppercase transition disabled:opacity-40 ${
              autoPatch ? "bg-rose-500 text-white" : "border border-slate-700 bg-slate-950 text-slate-300"
            }`}
          >
            {autoPatch ? "ON" : "OFF"}
          </button>
        </div>

        <div className="flex items-center justify-between border-t border-slate-800 pt-2">
          <div>
            <div className="text-[11px] font-semibold text-slate-100">Vision Diagnostics</div>
            <div className="text-[10px] text-slate-400">
              vision_diagnostics · {status?.vision_ready ? "Key Ready" : "Key Missing"}
            </div>
          </div>
          <button
            type="button"
            role="switch"
            aria-label="Toggle Vision Diagnostics"
            aria-checked={visionDiag}
            disabled={busy || !status}
            onClick={() => onUpdateConfig({ vision_diagnostics: !visionDiag })}
            className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold uppercase transition disabled:opacity-40 ${
              visionDiag ? "bg-sky-400 text-slate-950" : "border border-slate-700 bg-slate-950 text-slate-300"
            }`}
          >
            {visionDiag ? "ON" : "OFF"}
          </button>
        </div>
      </div>

      <div className="flex items-center justify-between gap-2 text-[10px] text-slate-400">
        <span>
          Limit: {status?.max_attempts_per_hour ?? 2}/hr · Cooldown: {status?.cooldown_s ?? 45}s
        </span>
        <button
          type="button"
          disabled={busy}
          onClick={onDiagnose}
          className="rounded-lg bg-rose-600 px-3 py-1.5 text-[11px] font-bold text-white transition hover:bg-rose-500 disabled:opacity-40"
        >
          {busy ? "Diagnosing..." : "Run Diagnose"}
        </button>
      </div>

      {statusMsg && (
        <div className="rounded-lg border border-rose-500/20 bg-slate-900/80 px-2.5 py-1.5 text-[11px] text-rose-100">
          {statusMsg}
        </div>
      )}

      {status?.recent && status.recent.length > 0 && (
        <div className="space-y-1 border-t border-slate-800 pt-2">
          <div className="text-[9px] font-bold uppercase tracking-[0.2em] text-slate-400">Recent Incidents</div>
          {status.recent.slice(0, 4).map((item, idx) => (
            <div key={`${item.ts ?? "i"}-${idx}`} className="rounded border border-slate-800/80 bg-slate-900/50 px-2 py-1 text-[10px]">
              <span className="font-semibold text-rose-300">{item.kind ?? item.action ?? "event"}</span>
              {item.status ? <span className="ml-1.5 text-slate-400">[{item.status}]</span> : null}
              {item.reason ? <div className="truncate text-slate-300">{item.reason}</div> : null}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

export function ControlDrawer(props: ControlDrawerProps) {
  if (!props.open) return null;

  const botsCount = props.bots?.length || 7;
  const jobsCount = props.jobs?.length ?? 0;

  const tabs: ReadonlyArray<readonly [DrawerTab, string]> = [
    ["engines", `Engines (${props.engineSummary?.live_ready ?? 0}/${props.engines.length})`],
    ["bots", `Bots (${botsCount})`],
    ["jobs", `Jobs (${jobsCount})`],
    ["selfdev", "Self-Dev"],
    ["skills", `Skills (${props.skills.length})`],
    ["memory", `Memory (${props.facts.length})`],
    ["repos", `Repos (${props.repos.length})`],
    ["selfheal", "Self-Heal"],
    ["zerotrust", "Zero-Trust"],
    ["keys", "Keys & UI"],
    ["audit", `Audit (${props.audit.length})`],
  ];

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-black/45 backdrop-blur-sm" onClick={props.onClose}>
      <div
        className="hud-drawer flex h-full w-full max-w-md flex-col gap-3 overflow-y-auto p-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <span className="hud-accent-text text-xs font-bold uppercase tracking-[0.26em]">Sprite Control Drawer</span>
          <button
            type="button"
            onClick={props.onClose}
            className="rounded-lg border border-slate-700 px-2 py-0.5 text-xs text-slate-300 hover:border-rose-400"
          >
            ✕
          </button>
        </div>

        <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Inspector Tabs">
          {tabs.map(([id, label]) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={props.activeTab === id}
              onClick={() => props.onSelectTab(id)}
              className={`rounded-lg px-2.5 py-1 text-[11px] font-semibold transition ${
                props.activeTab === id
                  ? "bg-rose-600 text-white"
                  : "border border-slate-800 bg-slate-950/60 text-slate-300 hover:border-rose-400/50"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {props.activeTab === "engines" && (
          <RepoEnginesPanel
            engines={props.engines}
            summary={props.engineSummary}
            statusMsg={props.engineMsg}
            onToggle={props.onToggleEngine}
            onProbe={props.onProbeEngine}
            onSearchFiles={props.onSearchEngineFiles}
          />
        )}
        {props.activeTab === "bots" && (
          <BotsPanel
            bots={props.bots ?? []}
            busy={props.botsBusy}
            statusMsg={props.botsMsg}
            selectedBotId={props.selectedBotId}
            onSelectBot={props.onSelectBot}
            onRunBot={props.onRunBot}
          />
        )}
        {props.activeTab === "jobs" && (
          <JobsPanel
            jobs={props.jobs ?? []}
            bots={props.bots ?? []}
            busy={props.jobsBusy}
            statusMsg={props.jobsMsg}
            onCreateJob={props.onCreateJob}
            onCancelJob={props.onCancelJob}
            onResumeJob={props.onResumeJob}
          />
        )}
        {props.activeTab === "selfdev" && (
          <SelfDevPanel
            files={props.selfDevFiles}
            pendingDraft={props.selfDevDraft}
            history={props.selfDevHistory}
            busy={props.selfDevBusy}
            statusMsg={props.selfDevMsg}
            onDraft={props.onSelfDevDraft}
            onApply={props.onSelfDevApply}
            onDiscard={props.onSelfDevDiscard}
            onRollback={props.onSelfDevRollback}
          />
        )}
        {props.activeTab === "skills" && <SkillDrawer skills={props.skills} />}
        {props.activeTab === "memory" && (
          <MemoryInspector
            facts={props.facts}
            decisions={props.decisions}
            episodes={props.episodes}
            memoryMsg={props.memoryMsg}
            onSearchDecisions={props.onSearchDecisions}
            onLogDecision={props.onLogDecision}
            onRefreshEpisodes={props.onRefreshEpisodes}
          />
        )}
        {props.activeTab === "repos" && (
          <RepoUpdatePanel
            repos={props.repos}
            busy={props.repoBusy}
            statusMsg={props.repoMsg}
            repoMode={props.repoMode}
            maxActiveSkills={props.maxActiveSkills}
            numCtx={props.numCtx}
            pinnedRepos={props.pinnedRepos}
            onIngest={props.onIngestRepo}
            onUpdateAll={props.onUpdateAllRepos}
            onChangeMode={props.onChangeRepoMode}
            onChangeMaxSkills={props.onChangeMaxSkills}
            onChangeNumCtx={props.onChangeNumCtx}
            onTogglePin={props.onTogglePin}
          />
        )}
        {props.activeTab === "selfheal" && (
          <SelfHealCard
            status={props.selfHealStatus}
            busy={props.selfHealBusy}
            statusMsg={props.selfHealMsg}
            onUpdateConfig={props.onUpdateSelfHealConfig}
            onDiagnose={props.onRunSelfHealDiagnose}
          />
        )}
        {props.activeTab === "zerotrust" && (
          <WinAiSecurityPanel
            status={props.winAiStatus ?? null}
            auditEntries={props.winAiAudit ?? []}
            auditOk={props.winAiAuditOk ?? null}
            skills={props.winAiSkills ?? []}
            kgFacts={props.winAiKgFacts ?? []}
            ragHits={props.winAiRagHits ?? []}
            quarantineResult={props.winAiQuarantine ?? null}
            busy={props.winAiBusy ?? false}
            statusMsg={props.winAiMsg ?? ""}
            onVerifyAudit={props.onVerifyWinAiAudit ?? (() => {})}
            onForgeSamples={props.onForgeWinAiSamples ?? (() => {})}
            onQuarantineScan={props.onWinAiQuarantineScan ?? (() => {})}
            onAddKgFact={props.onAddWinAiKgFact ?? (() => {})}
            onLookupKg={props.onLookupWinAiKg ?? (() => {})}
            onRagSearch={props.onWinAiRagSearch ?? (() => {})}
          />
        )}
        {props.activeTab === "keys" && (
          <KeysThemePanel
            keys={props.apiKeys}
            theme={props.theme}
            activeModel={props.activeModel}
            backups={props.backups}
            lastBackup={props.lastBackup}
            backupBusy={props.backupBusy}
            backupMsg={props.backupMsg}
            onThemeChange={props.onThemeChange}
            onSaveKey={props.onSaveKey}
            onDeleteKey={props.onDeleteKey}
            onCreateBackup={props.onCreateBackup}
          />
        )}
        {props.activeTab === "audit" && <AuditTimeline entries={props.audit} />}
      </div>
    </div>
  );
}

export function buildDrawerProps(
  core: ReturnType<typeof useCoreConnection>,
  state: {
    open: boolean;
    activeTab: DrawerTab;
    onSelectTab: (tab: DrawerTab) => void;
    onClose: () => void;
    selectedBotId?: string | null;
    onSelectBot?: (botId: string) => void;
  },
): ControlDrawerProps {
  return {
    ...state,
    engines: core.engines,
    engineSummary: core.engineSummary,
    engineMsg: core.engineMsg,
    onToggleEngine: (r, en) => void core.handleToggleEngine(r, en),
    onProbeEngine: (r) => void core.handleProbeEngine(r),
    onSearchEngineFiles: (r, q) => void core.handleSearchEngineFiles(r, q),
    bots: core.bots,
    botsBusy: core.botsBusy,
    botsMsg: core.botsMsg,
    onRunBot: (botId, prompt) => void core.handleRunBot(botId, prompt),
    jobs: core.jobs,
    jobsBusy: core.jobsBusy,
    jobsMsg: core.jobsMsg,
    onCreateJob: (payload) => void core.handleCreateJob(payload),
    onCancelJob: (jobId) => void core.handleCancelJob(jobId),
    onResumeJob: (jobId) => void core.handleResumeJob(jobId),
    selfDevFiles: core.selfDevFiles,
    selfDevDraft: core.selfDevDraft,
    selfDevHistory: core.selfDevHistory,
    selfDevBusy: core.selfDevBusy,
    selfDevMsg: core.selfDevMsg,
    onSelfDevDraft: (p, g) => void core.handleSelfDevDraft(p, g),
    onSelfDevApply: (id) => void core.handleSelfDevApply(id),
    onSelfDevDiscard: () => core.setSelfDevDraft(null),
    onSelfDevRollback: (id) => void core.handleSelfDevRollback(id),
    skills: core.skills,
    facts: core.facts,
    decisions: core.decisions,
    episodes: core.episodes,
    memoryMsg: core.memoryMsg,
    onSearchDecisions: (q) => void core.handleSearchDecisions(q),
    onLogDecision: (payload) => void core.handleLogDecision(payload),
    onRefreshEpisodes: (days) => void core.handleRefreshEpisodes(days),
    repos: core.repos,
    repoBusy: core.repoBusy,
    repoMsg: core.repoMsg,
    repoMode: core.repoMode,
    maxActiveSkills: core.maxActiveSkills,
    numCtx: core.numCtx,
    pinnedRepos: core.pinnedRepos,
    onIngestRepo: (u) => void core.handleIngestRepo(u),
    onUpdateAllRepos: () => void core.handleUpdateAllRepos(),
    onChangeRepoMode: (m) => void core.updateRuntimeSetting({ repo_mode: m }),
    onChangeMaxSkills: (n) => void core.updateRuntimeSetting({ max_active_skills: n }),
    onChangeNumCtx: (ctx) => void core.updateRuntimeSetting({ num_ctx: ctx }),
    onTogglePin: (name, pin) => void core.handleTogglePin(name, pin),
    selfHealStatus: core.selfHealStatus,
    selfHealBusy: core.selfHealBusy,
    selfHealMsg: core.selfHealMsg,
    onUpdateSelfHealConfig: (patch) => void core.handleUpdateSelfHealConfig(patch),
    onRunSelfHealDiagnose: () => void core.handleRunSelfHealDiagnose(),
    apiKeys: core.apiKeys,
    activeModel: core.activeModel,
    backups: core.backups,
    lastBackup: core.lastBackup,
    backupBusy: core.backupBusy,
    backupMsg: core.backupMsg,
    onCreateBackup: () => void core.handleCreateBackup(),
    theme: core.theme,
    onThemeChange: core.setTheme,
    onSaveKey: (n, v) => void core.handleSaveKey(n, v),
    onDeleteKey: (n) => void core.handleDeleteKey(n),
    audit: core.audit,
    winAiStatus: core.winAiStatus,
    winAiAudit: core.winAiAudit,
    winAiAuditOk: core.winAiAuditOk,
    winAiSkills: core.winAiSkills,
    winAiKgFacts: core.winAiKgFacts,
    winAiRagHits: core.winAiRagHits,
    winAiQuarantine: core.winAiQuarantine,
    winAiBusy: core.winAiBusy,
    winAiMsg: core.winAiMsg,
    onVerifyWinAiAudit: () => void core.handleVerifyWinAiAudit(),
    onForgeWinAiSamples: () => void core.handleForgeSampleSkills(),
    onWinAiQuarantineScan: (s, t) => void core.handleQuarantineScan(s, t),
    onAddWinAiKgFact: (p) => void core.handleAddKgFact(p),
    onLookupWinAiKg: (s, v) => void core.handleLookupKg(s, v),
    onWinAiRagSearch: (q) => void core.handleRagSearch(q),
  };
}
