// Runtime port of the KDNAWORK judgment animation system (brand/kdnawork-*.html).
// t is the only control quantity (brand/PARAMETERS.md):
//   static  — t=0, the original logo;
//   working — seamless 6s loading loop (ripple + sway, never enters the yellow ring);
//   finish  — plays the judgment tail (pause → yellow ring → restore) once, then onComplete.
// Geometry and timeline constants are copied verbatim from kdnawork-judgment.html;
// changing them desyncs the app from the brand source of truth.

import { useEffect, useRef } from "react";

export type BrandMarkMode = "static" | "working" | "finish" | "ambient";
// How the symbol is grounded (step 8, D18). "plate" is the brand source's own composition —
// the mark sits on its dark disc, which is what guarantees white-on-anything contrast on the
// boot splash. "ink" drops the disc and draws the SAME geometry in `currentColor`, so the mark
// can sit directly on a page surface (the first screen, the rail wordmark) without reading as a
// dark stain in the light theme. The symbol — ring + the three capsules — is one source either
// way; only the ground changes.
export type BrandMarkVariant = "plate" | "ink";

const CORE = [348, 510];
const RING_R = 63;
const BALL_N = 12;
const BASE_R = 8.5;
const AMP = 3.5;
const STEP = 360 / BALL_N;

const T_WORK = 6.0;
const SWAY_PERIOD_WORK = 3.0;
const WAVE_LAPS_PER_S = 0.5;
const BREATH_PERIOD = 2.0;

const T_FULL = 7.2;
const SWAY_L = -100;
const SWAY_R = 200;
const SWAY_PERIOD = 3.2;
const D_IN = 160.0;
const D_A = 168.0;
const D_B = 168.0;
const IN1 = [253.94, 251.58];
const A_OUT0 = [723.55, 256.69];
const B_OUT0 = [650.05, 791.67];
const WW = (2 * Math.PI) / 1.25;

const FINISH_FROM = 4.9;
const FINISH_TO = T_FULL;
const FINISH_SPEED = 1.4;
const BRIDGE_S = 0.35;
export const BRAND_FINISH_DURATION_MS = Math.ceil((BRIDGE_S + (FINISH_TO - FINISH_FROM) / FINISH_SPEED) * 1000);

function clamp(v: number, a: number, b: number) {
  return Math.min(b, Math.max(a, v));
}
function sstep(a: number, b: number, t: number) {
  t = clamp((t - a) / (b - a), 0, 1);
  return t * t * (3 - 2 * t);
}
function lerp(a: number, b: number, t: number) {
  return a + (b - a) * t;
}
function px(c: string) {
  return [parseInt(c.slice(1, 3), 16), parseInt(c.slice(3, 5), 16), parseInt(c.slice(5, 7), 16)];
}
function mix(a: string, b: string, t: number) {
  const A = px(a), B = px(b);
  return "#" + A.map((v, i) => Math.round(lerp(v, B[i], t)).toString(16).padStart(2, "0")).join("");
}

function ringSolid(t: number) {
  if (t < 0.35) return 1;
  if (t < 1.05) return 1 - sstep(0.35, 1.05, t);
  if (t < 5.05) return 0;
  if (t < 5.65) return sstep(5.05, 5.65, t);
  return 1;
}

function swayPhase(t: number) {
  const w = (2 * Math.PI) / SWAY_PERIOD, a = w / 0.70;
  const phConst = 0.5 * a * 0.49 + w * 2.95;
  const phFinal = -0.3398369094 + 2 * Math.PI;
  if (t < 0.35) return 0;
  if (t < 1.05) return 0.5 * a * (t - 0.35) * (t - 0.35);
  if (t < 4.00) return phConst - w * (4.00 - t);
  if (t < 4.85) return phConst + (phFinal - phConst) * sstep(4.00, 4.85, t);
  return phFinal;
}

function wavePhase(t: number) {
  const a = WW / 0.5;
  if (t <= 1.05) return 0;
  if (t < 1.55) return 0.5 * a * (t - 1.05) * (t - 1.05);
  if (t < 4.05) return 0.5 * a * 0.25 + WW * (t - 1.55);
  if (t < 4.55) return 0.5 * a * 0.25 + WW * 2.5 + WW * (t - 4.05) - 0.5 * a * (t - 4.05) * (t - 4.05);
  return 0.5 * a * 0.25 + WW * 2.5 + 0.5 * a * 0.25;
}

function ampF(t: number) {
  return sstep(0.45, 1.10, t) * (1 - sstep(4.45, 4.90, t));
}

export function BrandMark({
  size = 96,
  mode = "static",
  variant = "plate",
  cropped = false,
  accentCore = false,
  className,
  onComplete,
}: {
  size?: number;
  mode?: BrandMarkMode;
  variant?: BrandMarkVariant;
  cropped?: boolean;
  accentCore?: boolean;
  className?: string;
  onComplete?: () => void;
}) {
  const ringG = useRef<SVGGElement>(null);
  const ringWhite = useRef<SVGCircleElement>(null);
  const inLine = useRef<SVGLineElement>(null);
  const lineA = useRef<SVGLineElement>(null);
  const lineB = useRef<SVGLineElement>(null);
  const chain = useRef<SVGCircleElement[]>([]);
  const onCompleteRef = useRef(onComplete);
  onCompleteRef.current = onComplete;
  const live = useRef({ dx: 0, amp: 0, ph: 0 });
  const ink = variant === "ink";
  const inkRef = useRef(ink);
  inkRef.current = ink;
  // The symbol's own paint: the brand source draws it white (it was built for the dark disc);
  // the ink variant draws the identical geometry in the surrounding text color instead.
  const paint = ink ? "currentColor" : "#FFFFFF";

  useEffect(() => {
    const g = {
      ringG: ringG.current!,
      ringWhite: ringWhite.current!,
      inLine: inLine.current!,
      lineA: lineA.current!,
      lineB: lineB.current!,
      chain: chain.current,
    };
    const reduced =
      !!window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const setCapsules = (dx: number) => {
      const rcX = CORE[0] + dx, rcY = CORE[1];
      const ux = IN1[0] - rcX, uy = IN1[1] - rcY, u = Math.hypot(ux, uy);
      g.inLine.setAttribute("x1", String(rcX + (ux / u) * D_IN));
      g.inLine.setAttribute("y1", String(rcY + (uy / u) * D_IN));
      const vx = A_OUT0[0] - rcX, vy = A_OUT0[1] - rcY, v = Math.hypot(vx, vy);
      g.lineA.setAttribute("x1", String(rcX + (vx / v) * D_A));
      g.lineA.setAttribute("y1", String(rcY + (vy / v) * D_A));
      const wx = B_OUT0[0] - rcX, wy = B_OUT0[1] - rcY, w = Math.hypot(wx, wy);
      g.lineB.setAttribute("x1", String(rcX + (wx / w) * D_B));
      g.lineB.setAttribute("y1", String(rcY + (wy / w) * D_B));
    };
    const setBalls = (amp: number, ph: number, alpha: (i: number) => number) => {
      for (let i = 0; i < BALL_N; i++) {
        const ang = (i * STEP * Math.PI) / 180;
        const el = g.chain[i];
        el.setAttribute("cx", String(CORE[0] + RING_R * Math.cos(ang)));
        el.setAttribute("cy", String(CORE[1] + RING_R * Math.sin(ang)));
        el.setAttribute("r", String(Math.max(0.5, BASE_R + amp * Math.sin(ph - ang))));
        el.setAttribute("opacity", String(alpha(i)));
      }
    };
    const setRing = (opacity: number, yellow: number) => {
      // The ring is drawn as ONE stroked circle (r = RING_R, stroke-width = the annulus the
      // source's white circle minus hole carved out). That is geometrically identical to the
      // two-circle version AND leaves the inside genuinely transparent, which is what lets the
      // mark sit on a page surface without a plate behind it.
      if (!inkRef.current) {
        g.ringWhite.setAttribute("stroke", mix("#FFFFFF", "#FFC107", yellow));
      }
      g.ringWhite.setAttribute("opacity", String(opacity));
    };

    const judgment = (t: number) => {
      const sw = sstep(0.35, 1.05, t);
      const dx = (SWAY_L + (SWAY_R - SWAY_L) * (1 + Math.sin(swayPhase(t))) / 2) * sw;
      g.ringG.setAttribute("transform", "translate(" + dx + " 0)");
      setRing(ringSolid(t), sstep(5.05, 5.15, t) * (1 - sstep(6.35, 6.65, t)));
      setBalls(
        AMP * ampF(t) * (1 + 0.15 * Math.sin((2 * Math.PI * (t - 1.05)) / 2.0)),
        wavePhase(t),
        (i) =>
          sstep(0.35 + i * 0.05, 0.47 + i * 0.05, t) *
          (1 - sstep(5.05 + i * 0.03, 5.17 + i * 0.03, t)),
      );
      setCapsules(dx);
    };

    const working = (t: number) => {
      const dx = SWAY_L + (SWAY_R - SWAY_L) * (1 + Math.sin((2 * Math.PI * t) / SWAY_PERIOD_WORK)) / 2;
      g.ringG.setAttribute("transform", "translate(" + dx + " 0)");
      setRing(0, 0);
      const ph = 2 * Math.PI * WAVE_LAPS_PER_S * t;
      const amp = AMP * (1 + 0.15 * Math.sin((2 * Math.PI * t) / BREATH_PERIOD));
      setBalls(amp, ph, () => 1);
      setCapsules(dx);
      live.current = { dx, amp, ph };
    };

    if (mode === "static" || reduced) {
      judgment(0);
      if (reduced && mode === "finish") onCompleteRef.current?.();
      return;
    }

    const from = { ...live.current };
    // A delayed frame must catch up on the same monotonic clock as rAF, rather
    // than make the finite startup tail wait for additional rendered frames.
    const started = performance.now();
    let raf = 0;

    const loop = (now: number) => {
      const elapsed = Math.max(0, (now - started) / 1000);
      if (mode === "ambient") {
        judgment(elapsed % T_FULL);
      } else if (mode === "working") {
        working((now / 1000) % T_WORK);
      } else if (elapsed < BRIDGE_S) {
        const bridgeT = elapsed;
        const k = sstep(0, BRIDGE_S, bridgeT);
        const dx = lerp(from.dx, 0, k);
        g.ringG.setAttribute("transform", "translate(" + dx + " 0)");
        setRing(0, 0);
        setBalls(lerp(from.amp, 0, k), from.ph + 2 * Math.PI * WAVE_LAPS_PER_S * bridgeT, () => 1);
        setCapsules(dx);
      } else {
        const ft = FINISH_FROM + (elapsed - BRIDGE_S) * FINISH_SPEED;
        if (ft >= FINISH_TO) {
          judgment(0);
          onCompleteRef.current?.();
          return;
        }
        judgment(ft);
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [mode]);

  const markClass = [className, accentCore ? "brand-mark-accent-core" : ""].filter(Boolean).join(" ") || undefined;
  const ringPaint = accentCore ? "#e07438" : paint;
  return (
    <svg
      width={size}
      height={size}
      viewBox={cropped ? "145 165 680 680" : "0 0 1000 1000"}
      className={markClass}
      aria-hidden="true"
      style={{ display: "block" }}
    >
      {!ink && <circle cx="500" cy="500" r="420" fill="#211613" />}
      <g ref={ringG}>
        <circle
          ref={ringWhite}
          className="brand-mark-ring"
          cx="348"
          cy="510"
          r={RING_R}
          fill="none"
          stroke={ringPaint}
          strokeWidth={78 - 48}
        />
        <g>
          {Array.from({ length: BALL_N }, (_, i) => (
            <circle
              key={i}
              ref={(el) => {
                if (el) chain.current[i] = el;
              }}
              fill={ringPaint}
              opacity="0"
            />
          ))}
        </g>
      </g>
      <line ref={inLine} x1="293.28" y1="359.65" x2="253.94" y2="251.58" stroke={paint} strokeWidth="78" strokeLinecap="round" />
      <line ref={lineA} x1="487.28" y1="416.06" x2="723.55" y2="256.69" stroke={paint} strokeWidth="78" strokeLinecap="round" />
      <line ref={lineB} x1="470.87" y1="624.58" x2="650.05" y2="791.67" stroke={paint} strokeWidth="78" strokeLinecap="round" />
    </svg>
  );
}
