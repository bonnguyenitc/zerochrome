import React from "react";
import {
  AbsoluteFill,
  Composition,
  Sequence,
  interpolate,
  interpolateColors,
  registerRoot,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import { z } from "zod";

export const ShowcaseSchema = z.object({
  brand: z.string().min(1).default("RATTLE ENGINE"),
  tagline: z.string().min(1).default("ZERO-CHROMIUM TSX COMPILER"),
  speedup: z.number().min(1).max(100).default(18.4),
  accentHex: z.string().regex(/^#[0-9a-fA-F]{6}$/).default("#8b5cf6"),
});

export type ShowcaseProps = z.infer<typeof ShowcaseSchema>;

// Generate a smooth cubic Bezier sparkline SVG path up to `reveal` (0..1)
function buildSparklinePaths(points: Array<[number, number]>, reveal: number) {
  const maxIdx = Math.max(1, Math.min(points.length - 1, Math.floor(reveal * (points.length - 1))));
  const frac = Math.max(0, Math.min(1, reveal * (points.length - 1) - maxIdx));
  const vis: Array<[number, number]> = points.slice(0, maxIdx + 1);
  if (maxIdx < points.length - 1 && frac > 0.01) {
    const a = points[maxIdx];
    const b = points[maxIdx + 1];
    vis.push([a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac]);
  }
  if (vis.length < 2) {
    const p = points[0];
    return { strokeD: `M ${p[0]} ${p[1]}`, areaD: "", head: p };
  }
  let strokeD = `M ${vis[0][0].toFixed(1)} ${vis[0][1].toFixed(1)}`;
  for (let i = 0; i < vis.length - 1; i++) {
    const p0 = vis[i];
    const p1 = vis[i + 1];
    const midX = (p0[0] + p1[0]) / 2;
    strokeD += ` C ${midX.toFixed(1)} ${p0[1].toFixed(1)}, ${midX.toFixed(1)} ${p1[1].toFixed(1)}, ${p1[0].toFixed(1)} ${p1[1].toFixed(1)}`;
  }
  const last = vis[vis.length - 1];
  const first = vis[0];
  const areaD = `${strokeD} L ${last[0].toFixed(1)} 165 L ${first[0].toFixed(1)} 165 Z`;
  return { strokeD, areaD, head: last };
}

// Build an SVG elliptical arc path for a circular gauge (angle 0..355 deg from top)
function buildArcPath(cx: number, cy: number, r: number, sweepDeg: number) {
  const clamped = Math.max(2, Math.min(356, sweepDeg));
  const startRad = -Math.PI / 2;
  const endRad = startRad + (clamped * Math.PI) / 180;
  const x0 = cx + r * Math.cos(startRad);
  const y0 = cy + r * Math.sin(startRad);
  const x1 = cx + r * Math.cos(endRad);
  const y1 = cy + r * Math.sin(endRad);
  const largeArc = clamped > 180 ? 1 : 0;
  return `M ${x0.toFixed(1)} ${y0.toFixed(1)} A ${r} ${r} 0 ${largeArc} 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`;
}

const SPARK_POINTS: Array<[number, number]> = [
  [16, 138],
  [92, 124],
  [168, 132],
  [244, 96],
  [320, 104],
  [396, 68],
  [472, 74],
  [548, 42],
  [624, 50],
  [700, 22],
];

export const ChromiumKillerShowcase: React.FC<ShowcaseProps> = ({
  brand = "RATTLE ENGINE",
  tagline = "ZERO-CHROMIUM TSX COMPILER",
  speedup = 18.4,
  accentHex = "#8b5cf6",
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  // Animated ambient glow coordinates so backdrop-blur cards visibly frost over live light
  const orb1X = interpolate(frame, [0, 89], [22, 36]);
  const orb2X = interpolate(frame, [0, 89], [78, 64]);
  const orb3Y = interpolate(frame, [0, 89], [76, 62]);

  const headerSpring = spring({ frame, fps, config: { damping: 16, stiffness: 140 } });
  const heroSpring = spring({ frame: Math.max(0, frame - 6), fps, config: { damping: 15, stiffness: 130 } });
  const gaugeSpring = spring({ frame: Math.max(0, frame - 12), fps, config: { damping: 15, stiffness: 120 } });

  const sparkReveal = interpolate(frame, [8, 56], [0.08, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const { strokeD, areaD, head } = buildSparklinePaths(SPARK_POINTS, sparkReveal);

  const gaugeSweep = interpolate(frame, [10, 62], [24, 328], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const gaugePct = Math.round((gaugeSweep / 360) * 100);
  const shownSpeedup = (speedup * interpolate(heroSpring, [0, 1], [0.2, 1])).toFixed(1);

  const pulseColor = interpolateColors(
    Math.sin((frame / 30) * Math.PI * 2) * 0.5 + 0.5,
    [0, 1],
    ["#22d3ee", "#a78bfa"]
  );

  const bentoCards = [
    {
      label: "TAILWIND + GRID",
      value: "3-COL BENTO",
      sub: "NATIVE TRACK SIZING",
      borderCls: "border-cyan-400/25",
      pillBg: "bg-cyan-500/20",
      pillText: "text-cyan-300",
      accent: "#22d3ee",
      barPct: 92,
      delay: 16,
    },
    {
      label: "FROSTED GLASS",
      value: "BLUR 16PX",
      sub: "PAGEARENA NATIVE",
      borderCls: "border-fuchsia-400/25",
      pillBg: "bg-fuchsia-500/20",
      pillText: "text-fuchsia-300",
      accent: "#e879f9",
      barPct: 86,
      delay: 22,
    },
    {
      label: "VECTOR PATHS",
      value: "CUBIC + ARC",
      sub: "ZERO BROWSER DOM",
      borderCls: "border-emerald-400/25",
      pillBg: "bg-emerald-500/20",
      pillText: "text-emerald-300",
      accent: "#34d399",
      barPct: 96,
      delay: 28,
    },
  ];

  return (
    <AbsoluteFill className="bg-gradient-to-br from-[#060414] via-[#120828] to-[#06162c] text-white">
      {/* Ambient radial-gradient light fields behind frosted glass cards */}
      <div
        className="absolute inset-0"
        style={{
          background: `radial-gradient(circle at ${orb1X.toFixed(1)}% 28%, rgba(139, 92, 246, 0.52), transparent 52%)`,
        }}
      />
      <div
        className="absolute inset-0"
        style={{
          background: `radial-gradient(circle at ${orb2X.toFixed(1)}% 26%, rgba(6, 182, 212, 0.44), transparent 48%)`,
        }}
      />
      <div
        className="absolute inset-0"
        style={{
          background: `radial-gradient(circle at 52% ${orb3Y.toFixed(1)}%, rgba(236, 72, 153, 0.34), transparent 50%)`,
        }}
      />

      {/* Decorative high-contrast diagonal light bars behind cards so backdrop blur is unmistakable */}
      <div
        className="absolute top-[140px] left-[220px] w-[180px] h-[440px] rounded-3xl opacity-55"
        style={{
          background: "linear-gradient(135deg, #7c3aed, #06b6d4)",
        }}
      />
      <div
        className="absolute top-[190px] right-[180px] w-[150px] h-[380px] rounded-3xl opacity-45"
        style={{
          background: "linear-gradient(135deg, #ec4899, #6366f1)",
        }}
      />

      {/* Main Dashboard Layout */}
      <div className="relative flex flex-col w-full h-full px-8 pt-7 pb-16 gap-5">
        {/* Top Frosted Header Bar */}
        <div
          className="flex flex-row items-center justify-between px-6 py-4 rounded-2xl bg-slate-950/65 border border-white/15 backdrop-blur-md shadow-xl"
          style={{
            opacity: interpolate(headerSpring, [0, 1], [0, 1]),
            transform: `translateY(${interpolate(headerSpring, [0, 1], [-18, 0]).toFixed(1)}px)`,
          }}
        >
          <div className="flex flex-row items-center gap-4">
            {/* Custom SVG Logo Mark with curved paths + circle */}
            <div className="flex items-center justify-center w-11 h-11 rounded-xl bg-gradient-to-br from-violet-500 to-cyan-500 shadow-lg">
              <svg width={28} height={28} viewBox="0 0 32 32">
                <path
                  d="M 6 24 C 6 12, 14 6, 26 8 C 22 14, 18 18, 25 24 Z"
                  fill="#ffffff"
                  fillOpacity={0.92}
                />
                <circle cx={13} cy={14} r={3} fill="#1e1b4b" />
              </svg>
            </div>
            <div className="flex flex-col gap-1">
              <div className="text-xl font-bold text-white tracking-wider">{brand}</div>
              <div className="text-xs font-medium text-slate-300 tracking-wide">{tagline}</div>
            </div>
          </div>

          <div className="flex flex-row items-center gap-3">
            <div className="px-4 py-2 rounded-full bg-emerald-500/20 border border-emerald-400/35 text-xs font-bold text-emerald-300">
              NATIVE TIER A
            </div>
            <div className="px-4 py-2 rounded-full bg-white/10 border border-white/15 text-xs font-bold text-slate-200">
              {`FRAME ${String(frame).padStart(2, "0")} / 90`}
            </div>
          </div>
        </div>

        {/* 3-Column CSS Grid Bento Dashboard */}
        <div className="grid grid-cols-3 gap-5 flex-1">
          {/* Hero Analytics Card (spans 2 columns) */}
          <div
            className="col-span-2 flex flex-col justify-between p-6 rounded-2xl bg-slate-950/60 border border-white/15 backdrop-blur-lg shadow-2xl"
            style={{
              opacity: interpolate(heroSpring, [0, 1], [0, 1]),
              transform: `translateY(${interpolate(heroSpring, [0, 1], [22, 0]).toFixed(1)}px)`,
            }}
          >
            <div className="flex flex-row items-start justify-between">
              <div className="flex flex-col gap-1">
                <div className="text-xs font-bold text-cyan-300 uppercase tracking-widest">
                  RENDER THROUGHPUT BENCHMARK
                </div>
                <div className="text-4xl font-extrabold text-white">
                  {`${shownSpeedup}x FASTER`}
                </div>
              </div>
              <div className="px-3 py-1.5 rounded-xl bg-gradient-to-r from-violet-600/70 to-cyan-500/70 border border-white/20 text-xs font-bold text-white">
                0 BROWSER PROCESSES
              </div>
            </div>

            {/* Animated SVG Cubic Bezier Sparkline */}
            <div className="flex items-center justify-center w-full mt-2">
              <svg width={720} height={175} viewBox="0 0 720 175">
                {/* Horizontal grid lines */}
                <line x1={12} y1={35} x2={708} y2={35} stroke="#ffffff" strokeOpacity={0.1} strokeWidth={1} />
                <line x1={12} y1={85} x2={708} y2={85} stroke="#ffffff" strokeOpacity={0.1} strokeWidth={1} />
                <line x1={12} y1={135} x2={708} y2={135} stroke="#ffffff" strokeOpacity={0.1} strokeWidth={1} />
                {/* Filled translucent area beneath curve */}
                {areaD ? <path d={areaD} fill={accentHex} fillOpacity={0.22} /> : null}
                {/* Smooth cubic Bezier stroke */}
                <path d={strokeD} fill="none" stroke="#22d3ee" strokeWidth={4} />
                {/* Glowing live head marker */}
                <circle cx={head[0]} cy={head[1]} r={11} fill="#22d3ee" fillOpacity={0.28} />
                <circle cx={head[0]} cy={head[1]} r={5.5} fill="#ffffff" stroke="#22d3ee" strokeWidth={2.5} />
              </svg>
            </div>
          </div>

          {/* Right Column Radial Gauge Card */}
          <div
            className="col-span-1 flex flex-col items-center justify-between p-6 rounded-2xl bg-gradient-to-br from-violet-950/75 via-slate-950/70 to-indigo-950/75 border border-violet-400/25 backdrop-blur-lg shadow-2xl"
            style={{
              opacity: interpolate(gaugeSpring, [0, 1], [0, 1]),
              transform: `translateY(${interpolate(gaugeSpring, [0, 1], [22, 0]).toFixed(1)}px)`,
            }}
          >
            <div className="text-xs font-bold text-violet-300 uppercase tracking-widest">
              TIER A COVERAGE
            </div>

            {/* SVG Elliptical Arc Gauge */}
            <div className="relative flex items-center justify-center w-[156px] h-[156px]">
              <svg width={156} height={156} viewBox="0 0 156 156">
                <circle
                  cx={78}
                  cy={78}
                  r={60}
                  fill="none"
                  stroke="#ffffff"
                  strokeOpacity={0.12}
                  strokeWidth={12}
                />
                <path
                  d={buildArcPath(78, 78, 60, gaugeSweep)}
                  fill="none"
                  stroke={pulseColor}
                  strokeWidth={12}
                />
                <circle cx={78} cy={78} r={42} fill="#0f172a" fillOpacity={0.7} />
              </svg>
              <div className="absolute inset-0 flex flex-col items-center justify-center">
                <div className="text-3xl font-extrabold text-white">{`${gaugePct}%`}</div>
                <div className="text-xs font-semibold text-slate-300">NATIVE</div>
              </div>
            </div>

            <div className="w-full px-3 py-2 rounded-xl bg-white/10 border border-white/15 text-center text-xs font-bold text-slate-200">
              1280x720 AT 30 FPS
            </div>
          </div>

          {/* Bottom Row: 3 Equal Bento Cards across the 3-column CSS Grid */}
          {bentoCards.map((card, idx) => {
            const s = spring({
              frame: Math.max(0, frame - card.delay),
              fps,
              config: { damping: 15, stiffness: 135 },
            });
            const barW = Math.round(
              interpolate(frame, [card.delay, card.delay + 32], [8, card.barPct], {
                extrapolateLeft: "clamp",
                extrapolateRight: "clamp",
              })
            );
            return (
              <div
                key={card.label}
                className={`col-span-1 flex flex-col justify-between p-5 rounded-2xl bg-slate-950/60 border ${card.borderCls} backdrop-blur-md shadow-xl`}
                style={{
                  opacity: interpolate(s, [0, 1], [0, 1]),
                  transform: `translateY(${interpolate(s, [0, 1], [20, 0]).toFixed(1)}px)`,
                }}
              >
                <div className="flex flex-row items-center justify-between">
                  <div className={`px-3 py-1 rounded-full text-xs font-bold ${card.pillBg} ${card.pillText}`}>
                    {card.label}
                  </div>
                  <svg width={26} height={26} viewBox="0 0 24 24">
                    {idx === 0 ? (
                      <g fill={card.accent}>
                        <rect x={2} y={2} width={8} height={8} rx={2} />
                        <rect x={14} y={2} width={8} height={8} rx={2} fillOpacity={0.6} />
                        <rect x={2} y={14} width={20} height={8} rx={2} fillOpacity={0.85} />
                      </g>
                    ) : idx === 1 ? (
                      <g>
                        <ellipse cx={12} cy={12} rx={9} ry={6} fill={card.accent} fillOpacity={0.35} stroke={card.accent} strokeWidth={2} />
                        <circle cx={12} cy={12} r={3} fill="#ffffff" />
                      </g>
                    ) : (
                      <polyline
                        points="2,18 7,10 12,15 17,6 22,12"
                        fill="none"
                        stroke={card.accent}
                        strokeWidth={2.5}
                      />
                    )}
                  </svg>
                </div>

                <div className="flex flex-col gap-1 my-2">
                  <div className="text-2xl font-extrabold text-white">{card.value}</div>
                  <div className="text-xs font-medium text-slate-400">{card.sub}</div>
                </div>

                {/* Progress Bar Track */}
                <div className="w-full h-2.5 shrink-0 rounded-full bg-white/10 overflow-hidden mt-3">
                  <div
                    className="h-full rounded-full"
                    style={{
                      width: `${barW}%`,
                      background: `linear-gradient(to right, ${card.accent}, #ffffff)`,
                    }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Sequence-timed Floating Status Toast */}
      <Sequence from={30} durationInFrames={60}>
        <div
          className="absolute bottom-5 right-8 px-5 py-2.5 rounded-full bg-gradient-to-r from-violet-600/90 to-fuchsia-600/90 border border-white/25 shadow-2xl text-xs font-bold text-white text-center"
        >
          COMPILED + RENDERED WITHOUT CHROMIUM
        </div>
      </Sequence>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="ChromiumKillerShowcase"
    component={ChromiumKillerShowcase}
    durationInFrames={90}
    fps={30}
    width={1280}
    height={720}
    schema={ShowcaseSchema}
    defaultProps={{
      brand: "RATTLE ENGINE",
      tagline: "ZERO-CHROMIUM TSX COMPILER",
      speedup: 18.4,
      accentHex: "#8b5cf6",
    }}
  />
);

registerRoot(Root);
export default ChromiumKillerShowcase;
