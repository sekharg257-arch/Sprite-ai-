import { type FormEvent, useMemo, useState } from "react";
import type { MemoryDecision, MemoryEpisode, MemoryFact } from "../types";

export type MemorySubTab = "facts" | "decisions" | "timeline";

export function formatDateBadge(iso?: string): string {
  if (!iso) return "Unknown";
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso.slice(0, 10);
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const startThen = new Date(parsed.getFullYear(), parsed.getMonth(), parsed.getDate()).getTime();
  const diffDays = Math.floor((startToday - startThen) / 86_400_000);
  if (diffDays <= 0) return "Today";
  if (diffDays === 1) return "Yesterday";
  if (diffDays <= 7) return "Last week";
  return parsed.toISOString().slice(0, 10);
}

interface MemoryInspectorProps {
  facts: MemoryFact[];
  decisions?: MemoryDecision[];
  episodes?: MemoryEpisode[];
  memoryMsg?: string;
  onSearchDecisions?: (query: string) => void;
  onLogDecision?: (payload: { topic: string; decision: string; rationale?: string; tags?: string }) => void;
  onRefreshEpisodes?: (days?: number) => void;
}

export function MemoryInspector({
  facts,
  decisions = [],
  episodes = [],
  memoryMsg = "",
  onSearchDecisions,
  onLogDecision,
  onRefreshEpisodes,
}: MemoryInspectorProps) {
  const [subTab, setSubTab] = useState<MemorySubTab>("facts");
  const [query, setQuery] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [topic, setTopic] = useState("");
  const [decisionText, setDecisionText] = useState("");
  const [rationale, setRationale] = useState("");
  const [tags, setTags] = useState("");

  const qLower = query.trim().toLowerCase();
  const filteredFacts = useMemo(
    () =>
      !qLower
        ? facts
        : facts.filter((f) => `${f.category} ${f.key} ${f.value} ${f.source_trust}`.toLowerCase().includes(qLower)),
    [facts, qLower],
  );
  const filteredDecisions = useMemo(
    () =>
      !qLower
        ? decisions
        : decisions.filter((d) => `${d.topic} ${d.decision} ${d.rationale ?? ""} ${d.tags ?? ""}`.toLowerCase().includes(qLower)),
    [decisions, qLower],
  );
  const filteredEpisodes = useMemo(
    () =>
      !qLower
        ? episodes
        : episodes.filter((ep) => `${ep.bot_name ?? ""} ${ep.topic ?? ""} ${ep.summary} ${ep.tags ?? ""}`.toLowerCase().includes(qLower)),
    [episodes, qLower],
  );

  const handleQueryChange = (next: string) => {
    setQuery(next);
    if (subTab === "decisions" && onSearchDecisions) onSearchDecisions(next);
  };

  const handleSelectSubTab = (tab: MemorySubTab) => {
    setSubTab(tab);
    if (tab === "decisions" && onSearchDecisions) onSearchDecisions(query);
    if (tab === "timeline" && onRefreshEpisodes) onRefreshEpisodes(7);
  };

  const handleLogSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!topic.trim() || !decisionText.trim() || !onLogDecision) return;
    onLogDecision({
      topic: topic.trim(),
      decision: decisionText.trim(),
      rationale: rationale.trim() || undefined,
      tags: tags.trim() || undefined,
    });
    setTopic("");
    setDecisionText("");
    setRationale("");
    setTags("");
    setShowForm(false);
  };

  return (
    <section className="hud-card space-y-3 p-4" aria-label="Memory Inspector">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-bold uppercase tracking-[0.2em] text-sky-300">Memory (Redacted)</h3>
        <span className="text-[10px] text-slate-400">
          {subTab === "facts" ? filteredFacts.length : subTab === "decisions" ? filteredDecisions.length : filteredEpisodes.length}
        </span>
      </div>

      <input
        type="search"
        aria-label="Search Memory"
        value={query}
        onChange={(e) => handleQueryChange(e.target.value)}
        placeholder={`Search ${subTab}...`}
        className="w-full rounded-lg border border-slate-700 bg-slate-950/75 px-2.5 py-1.5 text-[11px] text-slate-100 placeholder-slate-500"
      />

      <div className="flex items-center justify-between gap-2">
        <div className="flex gap-1" role="tablist" aria-label="Memory Sub-Tabs">
          {(["facts", "decisions", "timeline"] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              role="tab"
              aria-selected={subTab === tab}
              onClick={() => handleSelectSubTab(tab)}
              className={`rounded-md px-2 py-1 text-[10px] font-bold uppercase tracking-wider transition ${
                subTab === tab
                  ? "bg-sky-600 text-white"
                  : "border border-slate-800 bg-slate-950/60 text-slate-300 hover:border-sky-400/50"
              }`}
            >
              {tab === "facts" ? "Facts" : tab === "decisions" ? "Decisions" : "Timeline"}
            </button>
          ))}
        </div>
        {subTab === "decisions" && (
          <button
            type="button"
            onClick={() => setShowForm((v) => !v)}
            className="rounded-md border border-emerald-400/40 bg-emerald-500/15 px-2 py-1 text-[10px] font-bold text-emerald-200 hover:bg-emerald-500/25"
          >
            {showForm ? "Hide Form" : "Log Decision"}
          </button>
        )}
      </div>

      {memoryMsg && (
        <div className="rounded border border-sky-400/25 bg-slate-950/70 px-2 py-1 text-[10px] text-sky-200">
          {memoryMsg}
        </div>
      )}

      {subTab === "decisions" && showForm && (
        <form onSubmit={handleLogSubmit} className="space-y-1.5 rounded-lg border border-slate-800 bg-slate-950/75 p-2.5 text-[11px]">
          <input
            type="text"
            aria-label="Decision Topic"
            value={topic}
            onChange={(e) => setTopic(e.target.value)}
            placeholder="Topic (e.g. Cloud Routing)"
            className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
          />
          <input
            type="text"
            aria-label="Decision Text"
            value={decisionText}
            onChange={(e) => setDecisionText(e.target.value)}
            placeholder="Decision made..."
            className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
          />
          <input
            type="text"
            aria-label="Decision Rationale"
            value={rationale}
            onChange={(e) => setRationale(e.target.value)}
            placeholder="Rationale (optional)"
            className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
          />
          <div className="flex gap-1.5">
            <input
              type="text"
              aria-label="Decision Tags"
              value={tags}
              onChange={(e) => setTags(e.target.value)}
              placeholder="Tags (comma separated)"
              className="min-w-0 flex-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-slate-100"
            />
            <button
              type="submit"
              disabled={!onLogDecision || !topic.trim() || !decisionText.trim()}
              className="rounded bg-emerald-600 px-2.5 py-1 text-[10px] font-bold text-white hover:bg-emerald-500 disabled:opacity-40"
            >
              Save Decision
            </button>
          </div>
        </form>
      )}

      {subTab === "facts" && (
        <ul className="max-h-56 space-y-2 overflow-y-auto pr-1 text-xs">
          {filteredFacts.length === 0 && <li className="text-slate-400">No semantic facts stored.</li>}
          {filteredFacts.map((f) => (
            <li key={f.id} className="rounded border border-slate-800 bg-slate-950/60 p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate font-semibold text-slate-100">
                  {f.category}.{f.key}
                </span>
                <span className="shrink-0 text-[10px] text-emerald-300">{f.source_trust}</span>
              </div>
              <p className="mt-1 break-words text-slate-300">{f.value}</p>
            </li>
          ))}
        </ul>
      )}

      {subTab === "decisions" && (
        <ul className="max-h-56 space-y-2 overflow-y-auto pr-1 text-xs">
          {filteredDecisions.length === 0 && <li className="text-slate-400">No decisions recorded yet.</li>}
          {filteredDecisions.map((d) => (
            <li key={d.id} className="rounded border border-slate-800 bg-slate-950/60 p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate font-semibold text-slate-100">{d.topic}</span>
                <span className="shrink-0 rounded-full border border-sky-400/35 bg-sky-500/10 px-1.5 py-0.5 text-[9px] font-semibold text-sky-200">
                  {formatDateBadge(d.created_at)}
                </span>
              </div>
              <p className="mt-1 break-words text-slate-200">{d.decision}</p>
              {d.rationale ? <p className="mt-0.5 text-[10px] text-slate-400">Why: {d.rationale}</p> : null}
              {d.tags ? <div className="mt-1 text-[9px] text-emerald-300/80">#{d.tags}</div> : null}
            </li>
          ))}
        </ul>
      )}

      {subTab === "timeline" && (
        <ul className="max-h-56 space-y-2 overflow-y-auto pr-1 text-xs">
          {filteredEpisodes.length === 0 && <li className="text-slate-400">No timeline episodes in the last 7 days.</li>}
          {filteredEpisodes.map((ep) => (
            <li key={ep.id} className="rounded border border-slate-800 bg-slate-950/60 p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate text-[10px] font-bold uppercase tracking-wider text-rose-300">
                  {ep.bot_name || ep.kind || "episode"}
                </span>
                <span className="shrink-0 rounded-full border border-amber-400/35 bg-amber-500/10 px-1.5 py-0.5 text-[9px] font-semibold text-amber-200">
                  {formatDateBadge(ep.created_at)}
                </span>
              </div>
              <p className="mt-1 break-words text-slate-200">{ep.summary}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
