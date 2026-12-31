import { useState } from "react";
import type { BackupCreateResult, BackupEntry } from "../types";

export interface ApiKeyStatus {
  key_name: string;
  provider: string;
  label: string;
  default_model: string;
  configured: boolean;
  source: string;
  hint: string;
  privacy_note?: string;
}

export type HudTheme = "spiderman" | "stark" | "obsidian";

interface KeysThemePanelProps {
  keys: ApiKeyStatus[];
  theme: HudTheme;
  activeModel?: string;
  backups?: BackupEntry[];
  lastBackup?: BackupCreateResult | null;
  backupBusy?: boolean;
  backupMsg?: string;
  onThemeChange: (t: HudTheme) => void;
  onSaveKey: (keyName: string, value: string) => void;
  onDeleteKey: (keyName: string) => void;
  onCreateBackup?: () => void;
}

const THEMES: Array<{ id: HudTheme; label: string; dot: string }> = [
  { id: "spiderman", label: "Spider-Man", dot: "#ef233c" },
  { id: "stark", label: "Stark Arc", dot: "#38bdf8" },
  { id: "obsidian", label: "Stealth", dot: "#10b981" },
];

const KEY_LABELS: Record<string, string> = {
  CLOUDFLARE_ACCOUNT_ID: "Cloudflare Account ID (Off-Laptop)",
  CLOUDFLARE_API_TOKEN: "Cloudflare API Token (Off-Laptop)",
};

const CLOUD_KEYS = new Set([
  "OPENAI_API_KEY",
  "OPENROUTER_API_KEY",
  "NVIDIA_API_KEY",
  "GEMINI_API_KEY",
  "CLOUDFLARE_ACCOUNT_ID",
  "CLOUDFLARE_API_TOKEN",
]);

function formatBytes(bytes?: number): string {
  if (!bytes || !Number.isFinite(bytes)) return "0 KB";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

export function KeysThemePanel({
  keys,
  theme,
  activeModel = "",
  backups = [],
  lastBackup = null,
  backupBusy = false,
  backupMsg = "",
  onThemeChange,
  onSaveKey,
  onDeleteKey,
  onCreateBackup,
}: KeysThemePanelProps) {
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const hasCloudConfigured =
    activeModel.startsWith("cloud:") || keys.some((k) => k.configured && CLOUD_KEYS.has(k.key_name));
  const hasCloudflareKey = keys.some((k) => k.key_name.startsWith("CLOUDFLARE_"));

  return (
    <section className="hud-card space-y-4 p-4" aria-label="API Keys Vault and UI Themes">
      <div>
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">HUD Theme</h3>
        <div className="mt-2 flex flex-wrap gap-2">
          {THEMES.map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => onThemeChange(t.id)}
              className={`flex items-center gap-1.5 rounded-full px-3 py-1 text-[11px] font-semibold ${
                theme === t.id ? "bg-slate-100 text-slate-950" : "border border-slate-700 text-slate-300"
              }`}
            >
              <span className="h-2 w-2 rounded-full" style={{ backgroundColor: t.dot }} />
              {t.label}
            </button>
          ))}
        </div>
      </div>

      {(hasCloudConfigured || hasCloudflareKey || activeModel === "cloud:cloudflare") && (
        <div
          className="rounded-xl border border-amber-400/45 bg-amber-950/35 p-2.5 text-[10px] text-amber-100"
          data-testid="off-laptop-notice"
        >
          <div className="flex items-center gap-1.5 font-bold uppercase tracking-[0.16em] text-amber-300">
            <span className="rounded bg-amber-500/25 px-1.5 py-0.5 text-[9px]">OFF-LAPTOP CLOUD</span>
            <span>Prompts leave your laptop</span>
          </div>
          <p className="mt-1 leading-relaxed text-amber-100/90">
            Cloud models (including <strong>cloud:cloudflare</strong> — 10k free Neurons/day) send prompt text over HTTPS to external providers. Switch to local Ollama for 100% on-device privacy.
          </p>
        </div>
      )}

      <div>
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">API Keys (DPAPI Vault)</h3>
        <p className="mt-1 text-[10px] text-slate-400">
          Encrypted locally with Windows DPAPI — never logged or stored in plain text. GitHub repos contain code/skills, not API keys; add OpenRouter or Cloudflare credentials to unlock cloud models.
        </p>
        <ul className="mt-2 space-y-2 text-xs">
          {keys.map((k) => {
            const displayLabel = KEY_LABELS[k.key_name] ?? k.label;
            const isCloud = CLOUD_KEYS.has(k.key_name) || k.key_name.startsWith("CLOUDFLARE_");
            return (
              <li key={k.key_name} className="rounded border border-slate-800 bg-slate-950/60 p-2">
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <div className="flex items-center gap-1.5">
                    <span className="font-semibold text-slate-100">{displayLabel}</span>
                    {isCloud && (
                      <span className="rounded border border-amber-400/35 bg-amber-500/10 px-1 py-0.5 text-[8px] font-bold uppercase text-amber-200">
                        OFF-LAPTOP CLOUD
                      </span>
                    )}
                  </div>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] ${
                      k.configured ? "bg-emerald-500/20 text-emerald-300" : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {k.configured ? `Active ${k.hint}` : "Not set"}
                  </span>
                </div>
                {k.privacy_note ? <p className="mt-0.5 text-[9px] text-amber-200/80">{k.privacy_note}</p> : null}
                <div className="mt-1.5 flex gap-1.5">
                  <input
                    type="password"
                    value={drafts[k.key_name] ?? ""}
                    onChange={(e) => setDrafts((prev) => ({ ...prev, [k.key_name]: e.target.value }))}
                    placeholder={`Paste ${displayLabel}`}
                    className="min-w-0 flex-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-100"
                  />
                  <button
                    type="button"
                    disabled={(drafts[k.key_name] ?? "").trim().length < 8}
                    onClick={() => {
                      onSaveKey(k.key_name, (drafts[k.key_name] ?? "").trim());
                      setDrafts((prev) => ({ ...prev, [k.key_name]: "" }));
                    }}
                    className="rounded bg-sky-600 px-2.5 py-1 text-[11px] font-bold text-white disabled:opacity-40"
                  >
                    Save
                  </button>
                  {k.configured && k.source === "dpapi_vault" && (
                    <button
                      type="button"
                      onClick={() => onDeleteKey(k.key_name)}
                      className="rounded border border-rose-500/40 px-2 py-1 text-[10px] text-rose-300"
                    >
                      Clear
                    </button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      </div>

      <div className="space-y-2 border-t border-slate-800 pt-3">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-emerald-300">Local Backup</h3>
            <p className="text-[10px] text-slate-400">Snapshots memory DB &amp; settings — excludes vault secrets.</p>
          </div>
          <button
            type="button"
            disabled={backupBusy || !onCreateBackup}
            onClick={() => onCreateBackup?.()}
            className="shrink-0 rounded-lg bg-emerald-600 px-2.5 py-1.5 text-[10px] font-bold text-white hover:bg-emerald-500 disabled:opacity-40"
          >
            {backupBusy ? "Backing up..." : "Create Local Backup"}
          </button>
        </div>

        {lastBackup?.ok && (
          <div className="rounded-lg border border-emerald-400/35 bg-emerald-950/35 p-2 text-[10px] text-emerald-100">
            <div className="font-semibold">
              Saved ({formatBytes(lastBackup.bytes)}) · excludes vault secrets
            </div>
            {lastBackup.backup_path ? (
              <div className="mt-0.5 break-all font-mono text-[9px] text-emerald-200/85">{lastBackup.backup_path}</div>
            ) : null}
          </div>
        )}

        {backupMsg && !lastBackup?.ok && (
          <div className="rounded border border-slate-700 bg-slate-950/70 px-2 py-1 text-[10px] text-slate-200">
            {backupMsg}
          </div>
        )}

        {backups.length > 0 && (
          <ul className="max-h-28 space-y-1 overflow-y-auto pr-1 text-[10px]">
            {backups.slice(0, 5).map((b, idx) => (
              <li key={`${b.backup_path}-${idx}`} className="flex items-center justify-between gap-2 rounded border border-slate-800 bg-slate-950/50 px-2 py-1">
                <span className="truncate font-mono text-[9px] text-slate-300">{b.name ?? b.backup_path}</span>
                <span className="shrink-0 text-slate-400">{formatBytes(b.bytes)}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
