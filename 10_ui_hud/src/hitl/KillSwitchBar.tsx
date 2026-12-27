interface KillSwitchBarProps {
  killed: boolean;
  onKill: () => void;
  onReset: () => void;
}

export function KillSwitchBar({ killed, onKill, onReset }: KillSwitchBarProps) {
  return (
    <div className="flex items-center gap-3">
      <span className="hidden text-[11px] uppercase tracking-wider text-slate-400 sm:inline">
        Ctrl+Alt+X · Double-Esc
      </span>
      {killed ? (
        <button
          type="button"
          onClick={onReset}
          className="rounded-lg border border-emerald-400/60 bg-emerald-600/20 px-3 py-1.5 text-xs font-bold uppercase tracking-wider text-emerald-300"
        >
          Resume Core
        </button>
      ) : (
        <button
          type="button"
          onClick={onKill}
          className="rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-bold uppercase tracking-wider text-white shadow hover:bg-rose-500"
        >
          Emergency Stop
        </button>
      )}
    </div>
  );
}
