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
