import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import type { ActivityTag, OrbState } from "../types";

const STATE_PALETTE: Record<OrbState, { color: string; glow: string; label: string; speed: number }> = {
  IDLE: { color: "#ff2e55", glow: "rgba(255,46,85,0.52)", label: 'LISTENING FOR "SPRITE"', speed: 0.004 },
  LISTENING: { color: "#38bdf8", glow: "rgba(56,189,248,0.62)", label: "LISTENING LIVE", speed: 0.015 },
  THINKING: { color: "#f59e0b", glow: "rgba(245,158,11,0.6)", label: "REASONING", speed: 0.024 },
  SPEAKING: { color: "#fb7185", glow: "rgba(251,113,133,0.65)", label: "RESPONDING LIVE", speed: 0.019 },
  EXECUTING: { color: "#10b981", glow: "rgba(16,185,129,0.6)", label: "EXECUTING TOOL", speed: 0.028 },
};

interface OrbCanvasProps {
  state: OrbState;
  activity?: ActivityTag;
  subtitle?: string;
}

export function OrbCanvas({ state, activity = "NONE", subtitle }: OrbCanvasProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [webglReady, setWebglReady] = useState(false);
  const speedRef = useRef(STATE_PALETTE[state].speed);
  const colorRef = useRef(STATE_PALETTE[state].color);

  useEffect(() => {
    speedRef.current = STATE_PALETTE[state].speed;
    colorRef.current = STATE_PALETTE[state].color;
  }, [state]);

  useEffect(() => {
    const host = containerRef.current;
    if (!host) return;
    let renderer: THREE.WebGLRenderer | null = null;
    try {
      renderer = new THREE.WebGLRenderer({ alpha: true, antialias: true });
    } catch {
      setWebglReady(false);
      return;
    }
    const size = 320;
    renderer.setSize(size, size);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    host.appendChild(renderer.domElement);
    setWebglReady(true);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(44, 1, 0.1, 100);
    camera.position.z = 3.85;

    // Outer neural geodesic lattice
    const geo = new THREE.IcosahedronGeometry(1.22, 3);
    const mat = new THREE.MeshBasicMaterial({ color: colorRef.current, wireframe: true, transparent: true, opacity: 0.34 });
    const mesh = new THREE.Mesh(geo, mat);
    scene.add(mesh);

    // Particle cloud halo for futuristic neural feel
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
    const pMat = new THREE.PointsMaterial({ color: colorRef.current, size: 0.032, transparent: true, opacity: 0.85 });
    const points = new THREE.Points(pGeo, pMat);
    scene.add(points);

    // Warm pulsing neural nucleus
    const coreGeo = new THREE.SphereGeometry(0.42, 32, 32);
    const coreMat = new THREE.MeshBasicMaterial({ color: "#ffb703", transparent: true, opacity: 0.65 });
    const core = new THREE.Mesh(coreGeo, coreMat);
    scene.add(core);

    const haloGeo = new THREE.SphereGeometry(0.76, 32, 32);
    const haloMat = new THREE.MeshBasicMaterial({ color: colorRef.current, transparent: true, opacity: 0.16 });
    const halo = new THREE.Mesh(haloGeo, haloMat);
    scene.add(halo);

    let rafId = 0;
    const renderLoop = () => {
      if (document.visibilityState === "visible") {
        mat.color.set(colorRef.current);
        pMat.color.set(colorRef.current);
        haloMat.color.set(colorRef.current);
        mesh.rotation.y += speedRef.current;
        mesh.rotation.x += speedRef.current * 0.35;
        points.rotation.y -= speedRef.current * 0.65;
        points.rotation.z += speedRef.current * 0.2;
        const pulse = 1 + Math.sin(Date.now() * 0.005) * (state === "IDLE" ? 0.04 : 0.14);
        core.scale.setScalar(pulse);
        halo.scale.setScalar(1 + (pulse - 1) * 0.6);
        renderer?.render(scene, camera);
      }
      rafId = requestAnimationFrame(renderLoop);
    };
    rafId = requestAnimationFrame(renderLoop);

    return () => {
      cancelAnimationFrame(rafId);
      geo.dispose();
      mat.dispose();
      pGeo.dispose();
      pMat.dispose();
      coreGeo.dispose();
      coreMat.dispose();
      haloGeo.dispose();
      haloMat.dispose();
      renderer?.dispose();
      renderer?.domElement.remove();
    };
  }, [state]);

  const palette = STATE_PALETTE[state];
  return (
    <div className="relative flex flex-col items-center justify-center gap-4" data-testid="orb-container" data-orb-state={state}>
      <div className="relative flex h-[320px] w-[320px] items-center justify-center sm:h-[360px] sm:w-[360px]">
        <div
          className="orb-ring-slow pointer-events-none absolute inset-0 rounded-full border border-dashed"
          style={{ borderColor: `${palette.color}44` }}
        />
        <div
          className="orb-ring-rev pointer-events-none absolute inset-5 rounded-full border"
          style={{ borderColor: `${palette.color}33`, borderTopColor: palette.color }}
        />
        <div
          ref={containerRef}
          className="relative flex h-[300px] w-[300px] items-center justify-center rounded-full sm:h-[320px] sm:w-[320px]"
          style={{ boxShadow: `0 0 90px ${palette.glow}, inset 0 0 55px ${palette.glow}` }}
        >
          {!webglReady && (
            <div
              className="flex h-44 w-44 items-center justify-center rounded-full border-2 text-5xl font-black tracking-widest"
              style={{ borderColor: palette.color, color: palette.color, boxShadow: `0 0 40px ${palette.glow}` }}
            >
              S
            </div>
          )}
        </div>
      </div>

      <div className="flex flex-col items-center gap-1">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.34em]">
          <span className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: palette.color, boxShadow: `0 0 12px ${palette.color}` }} />
          <span className="text-slate-100">{state}</span>
          {activity !== "NONE" && (
            <span className="rounded-full border border-rose-400/40 bg-rose-500/10 px-2 py-0.5 text-[10px] tracking-[0.16em] text-rose-200">
              {activity}
            </span>
          )}
        </div>
        <p className="text-[11px] uppercase tracking-[0.28em] text-rose-200/70">
          {subtitle ?? palette.label}
        </p>
      </div>
    </div>
  );
}
