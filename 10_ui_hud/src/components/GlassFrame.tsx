import type { ReactNode } from "react";
import type { HudTheme } from "../panels/KeysThemePanel";

interface GlassFrameProps {
  theme: HudTheme;
  isFullscreen?: boolean;
  topLeftTag?: string;
  bottomRightTag?: string;
  children: ReactNode;
}

export function GlassFrame({
  theme,
  isFullscreen = false,
  topLeftTag = "MK-II // LOCAL-FIRST",
  bottomRightTag = "127.0.0.1:8000",
  children,
}: GlassFrameProps) {
  const tickSize = isFullscreen ? "h-8 w-8" : "h-6 w-6";
  const offset = isFullscreen ? "inset-3" : "inset-2";

  return (
    <div
      className="web-grid relative flex h-screen w-screen flex-col overflow-hidden text-slate-100"
      data-theme={theme}
      data-fullscreen={isFullscreen ? "true" : "false"}
    >
      <div className="hud-scanlines pointer-events-none absolute inset-0 z-[1]" aria-hidden="true" />

      <div className={`pointer-events-none absolute ${offset} z-[2]`} aria-hidden="true">
        <span className={`hud-reticle absolute left-0 top-0 ${tickSize} rounded-tl-md border-l-2 border-t-2 opacity-70`} />
        <span className={`hud-reticle absolute right-0 top-0 ${tickSize} rounded-tr-md border-r-2 border-t-2 opacity-70`} />
        <span className={`hud-reticle absolute bottom-0 left-0 ${tickSize} rounded-bl-md border-b-2 border-l-2 opacity-70`} />
        <span className={`hud-reticle absolute bottom-0 right-0 ${tickSize} rounded-br-md border-b-2 border-r-2 opacity-70`} />
        <span className="hud-accent-text absolute bottom-0.5 left-9 hidden text-[8px] font-semibold uppercase tracking-[0.28em] opacity-45 sm:block">
          {topLeftTag}
        </span>
        <span className="hud-accent-text absolute bottom-0.5 right-9 hidden text-[8px] font-semibold uppercase tracking-[0.28em] opacity-45 sm:block">
          {bottomRightTag}
        </span>
      </div>

      {children}
    </div>
  );
}
