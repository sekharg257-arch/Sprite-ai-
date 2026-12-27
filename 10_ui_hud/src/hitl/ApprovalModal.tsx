import type { ToolProposal } from "../types";

interface ApprovalModalProps {
  proposal: ToolProposal | null;
  onApprove: (proposalId: string) => void;
  onReject: (proposalId: string) => void;
}

export function ApprovalModal({ proposal, onApprove, onReject }: ApprovalModalProps) {
  if (!proposal) return null;
  const untrusted = proposal.source_trust.startsWith("untrusted_");
  return (
    <div
      role="dialog"
      aria-label="Action Approval Required"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
    >
      <div className="hud-card w-full max-w-lg p-6 shadow-2xl">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-lg font-bold text-rose-400">HITL Approval Required</h2>
          <span className="rounded bg-rose-500/20 px-2 py-0.5 text-xs font-semibold text-rose-300">
            Tier {proposal.risk_tier}
          </span>
        </div>
        <p className="mt-2 text-sm text-slate-200">{proposal.summary}</p>
        <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
          <span className="rounded border border-slate-600 px-2 py-0.5 text-slate-300">
            {proposal.server_id}:{proposal.tool_name}
          </span>
          <span
            className={`rounded px-2 py-0.5 font-medium ${
              untrusted ? "bg-amber-500/20 text-amber-300" : "bg-emerald-500/20 text-emerald-300"
            }`}
          >
            trust: {proposal.source_trust}
          </span>
        </div>
        <pre className="mt-4 max-h-48 overflow-auto rounded-lg bg-slate-950/90 p-3 text-xs text-sky-200">
          {JSON.stringify(proposal.args, null, 2)}
        </pre>
        <div className="mt-5 flex justify-end gap-3">
          <button
            type="button"
            onClick={() => onReject(proposal.proposal_id)}
            className="rounded-lg border border-slate-600 px-4 py-2 text-sm font-medium text-slate-200 hover:bg-slate-800"
          >
            Reject
          </button>
          <button
            type="button"
            onClick={() => onApprove(proposal.proposal_id)}
            className="rounded-lg bg-rose-600 px-4 py-2 text-sm font-semibold text-white hover:bg-rose-500"
          >
            Approve
          </button>
        </div>
      </div>
    </div>
  );
}
