import { useState } from "react";

export interface ApiKeyStatus {
  key_name: string;
  provider: string;
  label: string;
  default_model: string;
  configured: boolean;
  source: string;
  hint: string;
}

export type HudTheme = "spiderman" | "stark" | "obsidian";

interface KeysThemePanelProps {
  keys: ApiKeyStatus[];
  theme: HudTheme;
  onThemeChange: (t: HudTheme) => void;
  onSaveKey: (keyName: string, value: string) => void;
  onDeleteKey: (keyName: string) => void;
}

const THEMES: Array<{ id: HudTheme; label: string; dot: string }> = [
  { id: "spiderman", label: "Spider-Man", dot: "#ef233c" },
  { id: "stark", label: "Stark Arc", dot: "#38bdf8" },
  { id: "obsidian", label: "Stealth", dot: "#10b981" },
];

export function KeysThemePanel({ keys, theme, onThemeChange, onSaveKey, onDeleteKey }: KeysThemePanelProps) {
  const [drafts, setDrafts] = useState<Record<string, string>>({});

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

      <div>
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">API Keys (DPAPI Vault)</h3>
        <p className="mt-1 text-[10px] text-slate-400">Encrypted locally with Windows DPAPI — never logged or stored in plain text. GitHub repos contain code/skills, not API keys; add an OpenRouter key to unlock Claude, Kimi, and Codex/GPT models.</p>
        <ul className="mt-2 space-y-2 text-xs">
          {keys.map((k) => (
            <li key={k.key_name} className="rounded border border-slate-800 bg-slate-950/60 p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-slate-100">{k.label}</span>
                <span
                  className={`rounded px-1.5 py-0.5 text-[10px] ${
                    k.configured ? "bg-emerald-500/20 text-emerald-300" : "bg-slate-800 text-slate-400"
                  }`}
                >
                  {k.configured ? `Active ${k.hint}` : "Not set"}
                </span>
              </div>
              <div className="mt-1.5 flex gap-1.5">
                <input
                  type="password"
                  value={drafts[k.key_name] ?? ""}
                  onChange={(e) => setDrafts((prev) => ({ ...prev, [k.key_name]: e.target.value }))}
                  placeholder={`Paste ${k.label} key`}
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
          ))}
        </ul>
      </div>
    </section>
  );
}
