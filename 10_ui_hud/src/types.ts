export type OrbState = "IDLE" | "LISTENING" | "THINKING" | "SPEAKING" | "EXECUTING";

export type ActivityTag = "NONE" | "CODE" | "SEARCH" | "SENTRY" | "SONIC" | "COGNITION";

export interface ToolProposal {
  proposal_id: string;
  tool_name: string;
  server_id: string;
  args: Record<string, unknown>;
  risk_tier: number;
  summary: string;
  source_trust: string;
}

export interface AuditEntry {
  event_id: string;
  event_type: string;
  orb_state: OrbState;
  activity: ActivityTag;
  summary: string;
  ts: string;
}

export interface SkillSummary {
  skill_id: string;
  name: string;
  domain: string;
  trigger: string;
}

export interface MemoryFact {
  id: string;
  category: string;
  key: string;
  value: string;
  source_trust: string;
}

export interface MemoryDecision {
  id: string;
  user_id?: string;
  topic: string;
  decision: string;
  rationale?: string;
  tags?: string;
  source?: string;
  created_at: string;
}

export interface MemoryEpisode {
  id: string;
  user_id?: string;
  bot_name?: string;
  kind?: string;
  topic?: string;
  summary: string;
  tags?: string;
  created_at: string;
}

export interface BackupEntry {
  name?: string;
  backup_path: string;
  bytes: number;
  created_at?: string;
  excluded?: string[];
}

export interface BackupCreateResult {
  ok: boolean;
  backup_path?: string;
  bytes?: number;
  kept?: number;
  excluded?: string[];
  error?: string;
}

export type JobStatus =
  | "PENDING"
  | "PLANNING"
  | "EXECUTING"
  | "TESTING"
  | "VERIFYING"
  | "WAITING_APPROVAL"
  | "PAUSED"
  | "DONE"
  | "FAILED"
  | "CANCELLED";

export interface AgentJob {
  job_id: string;
  id?: string;
  title: string;
  goal: string;
  bot_id: string;
  status: JobStatus;
  step?: string | null;
  current_step?: string | null;
  steps?: string[];
  plan_text?: string | null;
  verification_log?: string | null;
  tests_passed?: boolean | null;
  progress_pct?: number | null;
  approval_proposal_id?: string | null;
  error?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface BotSpecItem {
  bot_id: string;
  name: string;
  description: string;
  icon?: string;
  allowed_tools: string[];
  requires_confirm: boolean;
  memory_scope: string;
  last_used_at?: string | null;
  runs_count?: number;
}

export interface ChatTurn {
  id: string;
  role: "user" | "sprite";
  text: string;
  tool?: string | null;
  model?: string | null;
}

export interface TelemetryData {
  gpu?: string;
  vram_used_mb?: number;
  vram_total_mb?: number;
  gpu_util_pct?: number;
  temp_c?: number;
  ram_used_pct?: number;
  ram_avail_gb?: number;
  disk_free_gb?: number;
  online?: boolean | null;
}

export interface WinAiStatus {
  available: boolean;
  kill_epoch: number;
  killed: boolean;
  audit_chain_valid: boolean;
  audit_count: number;
  lease_key_id: string;
  kg_facts_count: number;
  rag_chunks_count: number;
  forged_skills_count: number;
  approved_skills_count: number;
  quarantined_skills_count: number;
  loop_guard_cooling: number;
  pwa_available: boolean;
  pwa_url: string;
  telegram_locked: boolean;
  telegram_configured: boolean;
}

export interface WinAiAuditEntry {
  seq?: number;
  actor?: string;
  action?: string;
  outcome?: string;
  detail?: string;
  reason?: string;
  ts?: string;
  hash?: string;
}

export interface WinAiSkill {
  skill_id: string;
  name?: string;
  version?: number;
  status: string;
  description?: string;
  code_sha256?: string;
}

export interface WinAiKgFact {
  fact_id?: string;
  subject: string;
  predicate: string;
  object: string;
  valid_from?: string;
  valid_to?: string | null;
  recorded_from?: string;
  source_taint?: string | number;
}

export interface WinAiRagHit {
  chunk_id?: string;
  text: string;
  source?: string;
  taint?: string | number;
  score?: number;
  rrf_score?: number;
}

export interface WinAiQuarantineResult {
  ok: boolean;
  taint: string;
  injection_flags: string[];
  summary: string | Record<string, unknown>;
  blocked_sinks: string[];
  error?: string;
}
