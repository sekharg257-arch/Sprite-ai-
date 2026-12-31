import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import type { HudTheme } from "../panels/KeysThemePanel";
import type { ActivityTag, OrbState } from "../types";

interface ThemePalette {
  ring: string;
  nucleus: string;
  halo: string;
  glow: string;
}

const THEME_PALETTES: Record<HudTheme, ThemePalette> = {
  spiderman: {
    ring: "#e62429",
    nucleus: "#fb7185",
    halo: "#ff2e55",
    glow: "rgba(230,36,41,0.52)",
  },
  stark: {
    ring: "#38bdf8",
    nucleus: "#fbbf24",
    halo: "#0ea5e9",
    glow: "rgba(56,189,248,0.56)",
  },
  obsidian: {
    ring: "#10b981",
    nucleus: "#2dd4bf",
    halo: "#059669",
    glow: "rgba(16,185,129,0.52)",
  },
};

const STATE_META: Record<OrbState, { overrideColor?: string; label: string; speed: number; basePulse: number }> = {
  IDLE: { label: 'LISTENING FOR "SPRITE"', speed: 0.004, basePulse: 0.04 },
  LISTENING: { overrideColor: "#38bdf8", label: "LISTENING LIVE", speed: 0.015, basePulse: 0.1 },
  THINKING: { overrideColor: "#f59e0b", label: "REASONING", speed: 0.024, basePulse: 0.12 },
  SPEAKING: { label: "RESPONDING LIVE", speed: 0.019, basePulse: 0.14 },
  EXECUTING: { overrideColor: "#10b981", label: "EXECUTING TOOL", speed: 0.028, basePulse: 0.13 },
};

function clampUnit(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

function getEffectiveColors(state: OrbState, theme: HudTheme): { primary: string; nucleus: string; glow: string } {
  const base = THEME_PALETTES[theme];
  const meta = STATE_META[state];
  if (!meta.overrideColor || (theme === "stark" && state === "LISTENING") || (theme === "obsidian" && state === "EXECUTING")) {
    return { primary: base.ring, nucleus: base.nucleus, glow: base.glow };
  }
  return { primary: meta.overrideColor, nucleus: base.nucleus, glow: `${meta.overrideColor}88` };
}

interface OrbCanvasProps {
  state: OrbState;
  activity?: ActivityTag;
  subtitle?: string;
  theme?: HudTheme;
  audioLevel?: number;
}

export function OrbCanvas({ state, activity = "NONE", subtitle, theme = "spiderman", audioLevel = 0 }: OrbCanvasProps) {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const canvasHostRef = useRef<HTMLDivElement | null>(null);
  const [webglReady, setWebglReady] = useState(false);

  const colors = getEffectiveColors(state, theme);
  const stateRef = useRef<OrbState>(state);
  const colorsRef = useRef(colors);
  const audioRef = useRef(clampUnit(audioLevel));

  stateRef.current = state;
  colorsRef.current = colors;
  audioRef.current = clampUnit(audioLevel);

  useEffect(() => {
    const host = canvasHostRef.current;
    const stage = stageRef.current;
    if (!host || !stage) return;

    let renderer: THREE.WebGLRenderer | null = null;
    try {
      renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true });
    } catch {
      setWebglReady(false);
      return;
    }

    const measure = () => {
      const rect = stage.getBoundingClientRect();
      const raw = Math.round(rect.width > 0 ? rect.width * 0.88 : 300);
      return Math.max(200, Math.min(400, raw));
    };

    const initialSize = measure();
    renderer.setSize(initialSize, initialSize);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    host.appendChild(renderer.domElement);
    setWebglReady(true);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(44, 1, 0.1, 100);
    camera.position.z = 3.9;

    const geo = new THREE.IcosahedronGeometry(1.22, 3);
    const mat = new THREE.MeshBasicMaterial({ color: colorsRef.current.primary, wireframe: true, transparent: true, opacity: 0.34 });
    const mesh = new THREE.Mesh(geo, mat);
    scene.add(mesh);

    const arcGeo = new THREE.TorusGeometry(1.48, 0.018, 12, 96);
    const arcMat = new THREE.MeshBasicMaterial({ color: colorsRef.current.nucleus, transparent: true, opacity: 0.45 });
    const arcRing = new THREE.Mesh(arcGeo, arcMat);
    arcRing.rotation.x = Math.PI * 0.38;
    scene.add(arcRing);

    const particleCount = 620;
    const positions = new Float32Array(particleCount * 3);
    for (let i = 0; i < particleCount; i += 1) {
      const phi = Math.acos(1 - (2 * (i + 0.5)) / particleCount);
      const theta = Math.PI * (1 + Math.sqrt(5)) * i;
      const r = 1.18 + (i % 7) * 0.025;
      positions[i * 3] = r * Math.sin(phi) * Math.cos(theta);
      positions[i * 3 + 1] = r * Math.cos(phi);
      positions[i * 3 + 2] = r * Math.sin(phi) * Math.sin(theta);
    }
    const pGeo = new THREE.BufferGeometry();
    pGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    const pMat = new THREE.PointsMaterial({ color: colorsRef.current.primary, size: 0.032, transparent: true, opacity: 0.85 });
    const points = new THREE.Points(pGeo, pMat);
    scene.add(points);

    const coreGeo = new THREE.SphereGeometry(0.28, 32, 32);
    const coreMat = new THREE.MeshBasicMaterial({ color: colorsRef.current.nucleus, transparent: true, opacity: 0.52 });
    const core = new THREE.Mesh(coreGeo, coreMat);
    scene.add(core);

    const haloGeo = new THREE.SphereGeometry(0.68, 32, 32);
    const haloMat = new THREE.MeshBasicMaterial({ color: colorsRef.current.primary, transparent: true, opacity: 0.14 });
    const halo = new THREE.Mesh(haloGeo, haloMat);
    scene.add(halo);

    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(() => {
        const next = measure();
        renderer?.setSize(next, next);
      });
      ro.observe(stage);
    }

    const reducedMotion =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    let smoothedAudio = 0;
    let rafId = 0;
    const renderLoop = () => {
      if (document.visibilityState === "visible") {
        const meta = STATE_META[stateRef.current];
        const col = colorsRef.current;
        mat.color.set(col.primary);
        pMat.color.set(col.primary);
        haloMat.color.set(col.primary);
        coreMat.color.set(col.nucleus);
        arcMat.color.set(col.nucleus);

        smoothedAudio += (audioRef.current - smoothedAudio) * 0.22;
        const speedMult = reducedMotion ? 0 : 1 + smoothedAudio * 0.85;
        mesh.rotation.y += meta.speed * speedMult;
        mesh.rotation.x += meta.speed * 0.35 * speedMult;
        points.rotation.y -= meta.speed * 0.65 * speedMult;
        points.rotation.z += meta.speed * 0.2 * speedMult;
        arcRing.rotation.z += meta.speed * 0.9 * speedMult;

        const wave = reducedMotion ? 0 : Math.sin(Date.now() * 0.005) * meta.basePulse;
        const pulse = 1 + wave + smoothedAudio * 0.28;
        core.scale.setScalar(pulse);
        halo.scale.setScalar(1 + (pulse - 1) * 0.72);
        haloMat.opacity = 0.15 + smoothedAudio * 0.18;
        renderer?.render(scene, camera);
      }
      rafId = requestAnimationFrame(renderLoop);
    };
    rafId = requestAnimationFrame(renderLoop);

    return () => {
      cancelAnimationFrame(rafId);
      ro?.disconnect();
      geo.dispose();
      mat.dispose();
      arcGeo.dispose();
      arcMat.dispose();
      pGeo.dispose();
      pMat.dispose();
      coreGeo.dispose();
      coreMat.dispose();
      haloGeo.dispose();
      haloMat.dispose();
      renderer?.dispose();
      renderer?.domElement.remove();
    };
  }, []);

  const meta = STATE_META[state];
  const level = clampUnit(audioLevel);
  const haloScale = 1 + level * 0.12;

  return (
    <div
      className="relative flex flex-col items-center justify-center gap-3"
      data-testid="orb-container"
      data-orb-state={state}
      data-theme-palette={theme}
      data-audio-level={level.toFixed(2)}
    >
      <div ref={stageRef} className="orb-stage relative flex items-center justify-center">
        <div
          className="orb-ring-slow pointer-events-none absolute inset-0 rounded-full border border-dashed"
          style={{ borderColor: `${colors.primary}55` }}
        />
        <div
          className="orb-ring-rev pointer-events-none absolute inset-3 rounded-full border-2 border-dotted"
          style={{
            borderTopColor: colors.nucleus,
            borderRightColor: `${colors.nucleus}40`,
            borderBottomColor: `${colors.nucleus}40`,
            borderLeftColor: `${colors.nucleus}40`,
          }}
        />
        <div
          className="orb-ring-mid pointer-events-none absolute inset-6 rounded-full border"
          style={{
            borderTopColor: colors.primary,
            borderRightColor: `${colors.primary}38`,
            borderBottomColor: `${colors.nucleus}aa`,
            borderLeftColor: `${colors.primary}38`,
          }}
        />
        <div
          className="pointer-events-none absolute inset-9 rounded-full border"
          style={{ borderColor: `${colors.primary}28`, boxShadow: `inset 0 0 28px ${colors.glow}` }}
        />
        <div
          ref={canvasHostRef}
          className="relative flex h-[86%] w-[86%] items-center justify-center rounded-full transition-transform duration-75"
          style={{
            boxShadow: `0 0 ${Math.round(80 + level * 50)}px ${colors.glow}, inset 0 0 48px ${colors.glow}`,
            background: `radial-gradient(circle, ${colors.nucleus}22 0%, ${colors.primary}10 42%, transparent 72%)`,
            transform: `scale(${haloScale.toFixed(3)})`,
          }}
        >
          {!webglReady && (
            <div
              className="hud-pulse flex h-[56%] w-[56%] items-center justify-center rounded-full border-2 text-5xl font-black tracking-widest"
              style={{
                borderColor: colors.primary,
                color: colors.nucleus,
                boxShadow: `0 0 44px ${colors.glow}, inset 0 0 24px ${colors.glow}`,
                background: `radial-gradient(circle, ${colors.nucleus}28 0%, transparent 70%)`,
              }}
            >
              S
            </div>
          )}
        </div>
      </div>

      <div className="flex flex-col items-center gap-1">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.32em]">
          <span
            className="inline-block h-2 w-2 rounded-full"
            style={{ backgroundColor: colors.primary, boxShadow: `0 0 12px ${colors.primary}` }}
          />
          <span className="text-slate-100">{state}</span>
          {activity !== "NONE" && (
            <span className="hud-accent-text rounded-full border border-current/40 bg-white/5 px-2 py-0.5 text-[10px] tracking-[0.16em]">
              {activity}
            </span>
          )}
        </div>
        <p className="hud-accent-text text-[11px] uppercase tracking-[0.26em] opacity-80">
          {subtitle ?? meta.label}
        </p>
      </div>
    </div>
  );
}
