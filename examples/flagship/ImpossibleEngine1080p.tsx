import React from "react";
import {
  AbsoluteFill,
  Audio,
  Composition,
  interpolate,
  interpolateColors,
  registerRoot,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import {
  useAudioBands,
  useAudioData,
  useBeatImpulse,
  useSpringOnBeat,
  visualizeAudio,
} from "@remotion/media-utils";

const AUDIO_SRC = "./eleven_v3_score.wav";

// Align frame 0 with 3.80s (frame 114) of the 124 BPM stereo score so every beat
// drives the 6.0s showcase with broadcast-compliant -19.8 LUFS / -3.5 dBTP audio.
const AUDIO_OFFSET_FRAMES = 114;

function dbScale(mag: number, minDb = -60, maxDb = -12): number {
  const db = 20 * Math.log10(Math.max(1e-5, mag));
  const norm = (db - minDb) / (maxDb - minDb);
  return Math.max(0.06, Math.min(1, norm));
}

function buildCubicCurvePath(
  values: number[],
  width: number,
  height: number,
  padX = 16,
  padTop = 18,
  padBottom = 14
) {
  const n = values.length;
  const usableW = width - padX * 2;
  const usableH = height - padTop - padBottom;
  const pts: Array<[number, number]> = values.map((v, i) => {
    const x = padX + (i / Math.max(1, n - 1)) * usableW;
    const y = height - padBottom - Math.max(0, Math.min(1, v)) * usableH;
    return [x, y];
  });
  if (pts.length < 2) {
    return { strokeD: "", areaD: "", points: pts };
  }
  let strokeD = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i];
    const p1 = pts[i + 1];
    const mx = (p0[0] + p1[0]) / 2;
    strokeD += ` C ${mx.toFixed(1)} ${p0[1].toFixed(1)}, ${mx.toFixed(1)} ${p1[1].toFixed(1)}, ${p1[0].toFixed(1)} ${p1[1].toFixed(1)}`;
  }
  const last = pts[pts.length - 1];
  const first = pts[0];
  const baseY = (height - padBottom).toFixed(1);
  const areaD = `${strokeD} L ${last[0].toFixed(1)} ${baseY} L ${first[0].toFixed(1)} ${baseY} Z`;
  return { strokeD, areaD, points: pts };
}

function buildPartialCubicPath(
  points: Array<[number, number]>,
  reveal: number,
  baseY: number
) {
  const clamped = Math.max(0.05, Math.min(1, reveal));
  const scaled = clamped * (points.length - 1);
  const maxIdx = Math.max(1, Math.min(points.length - 1, Math.floor(scaled)));
  const frac = Math.max(0, Math.min(1, scaled - maxIdx));
  const vis: Array<[number, number]> = points.slice(0, maxIdx + 1);
  if (maxIdx < points.length - 1 && frac > 0.01) {
    const a = points[maxIdx];
    const b = points[maxIdx + 1];
    vis.push([a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac]);
  }
  let strokeD = `M ${vis[0][0].toFixed(1)} ${vis[0][1].toFixed(1)}`;
  for (let i = 0; i < vis.length - 1; i++) {
    const p0 = vis[i];
    const p1 = vis[i + 1];
    const mx = (p0[0] + p1[0]) / 2;
    strokeD += ` C ${mx.toFixed(1)} ${p0[1].toFixed(1)}, ${mx.toFixed(1)} ${p1[1].toFixed(1)}, ${p1[0].toFixed(1)} ${p1[1].toFixed(1)}`;
  }
  const last = vis[vis.length - 1];
  const first = vis[0];
  const areaD = `${strokeD} L ${last[0].toFixed(1)} ${baseY.toFixed(1)} L ${first[0].toFixed(1)} ${baseY.toFixed(1)} Z`;
  return { strokeD, areaD, head: last };
}

function buildArcPath(cx: number, cy: number, r: number, sweepDeg: number) {
  const clamped = Math.max(4, Math.min(355, sweepDeg));
  const startRad = -Math.PI / 2;
  const endRad = startRad + (clamped * Math.PI) / 180;
  const x0 = cx + r * Math.cos(startRad);
  const y0 = cy + r * Math.sin(startRad);
  const x1 = cx + r * Math.cos(endRad);
  const y1 = cy + r * Math.sin(endRad);
  const largeArc = clamped > 180 ? 1 : 0;
  return `M ${x0.toFixed(1)} ${y0.toFixed(1)} A ${r} ${r} 0 ${largeArc} 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`;
}

const BENCH_CURVE_POINTS: Array<[number, number]> = [
  [36, 178],
  [180, 166],
  [335, 148],
  [495, 134],
  [655, 114],
  [815, 76],
  [975, 42],
  [1070, 26],
];

export const ImpossibleEngine1080p: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const audioFrame = frame + AUDIO_OFFSET_FRAMES;

  // Strike E: Native C/AVX2+FMA beat-locked audio analysis hooks
  const audioData = useAudioData(AUDIO_SRC);
  const bands = useAudioBands(audioData, {
    frameOffset: AUDIO_OFFSET_FRAMES,
    normalize: true,
  });
  const beat = useBeatImpulse(audioData, {
    frameOffset: AUDIO_OFFSET_FRAMES,
    decaySec: 0.16,
  });
  const springPunch = useSpringOnBeat(audioData, {
    frameOffset: AUDIO_OFFSET_FRAMES,
    trigger: "beat",
    config: { damping: 12, stiffness: 210, mass: 0.72 },
  });

  const rawSpectrum = visualizeAudio({
    fps,
    frame: audioFrame,
    audioData,
    numberOfSamples: 128,
    smoothing: true,
  });

  // 32 log-spaced FFT bands with studio +3 dB/octave pink-spectrum tilt
  const bars32: number[] = [];
  for (let i = 0; i < 32; i++) {
    const t = i / 31;
    const bStart = Math.floor(Math.pow(t, 1.85) * 68);
    const bEnd = Math.max(
      bStart + 1,
      Math.floor(Math.pow(Math.min(1, (i + 1) / 31), 1.85) * 68)
    );
    let peakMag = 0;
    for (let b = bStart; b < Math.min(128, bEnd); b++) {
      if (rawSpectrum[b] > peakMag) peakMag = rawSpectrum[b];
    }
    const pinkTilt = Math.pow(1 + i * 0.65, 0.88);
    const baseVal = dbScale(peakMag * pinkTilt, -60, -13);
    const beatBoost =
      i < 8 ? 1 + beat.kickImpulse * 0.16 : 1 + beat.impulse * 0.1;
    bars32.push(Math.min(1, baseVal * beatBoost));
  }

  const punch = Math.max(0, Math.min(1.25, springPunch));
  const isImpact = beat.isBeat || beat.isKick || beat.impulse > 0.72;
  const bpmText = audioData ? audioData.bpm.toFixed(1) : "123.8";
  const beatNum = Math.max(1, beat.beatIndex + 1);

  // Act choreography: Act 1 (0..60), Act 2 (60..120), Act 3 (120..180)
  // Smooth 6-frame crossfades prevent luminance flicker while keeping each act crisp.
  const act1Opacity =
    frame <= 54
      ? 1
      : frame < 63
        ? interpolate(frame, [54, 63], [1, 0], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
          })
        : 0;
  const act2Opacity =
    frame < 56
      ? 0
      : frame <= 63
        ? interpolate(frame, [56, 63], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
          })
        : frame <= 114
          ? 1
          : frame < 123
            ? interpolate(frame, [114, 123], [1, 0], {
                extrapolateLeft: "clamp",
                extrapolateRight: "clamp",
              })
            : 0;
  const act3Opacity =
    frame < 116
      ? 0
      : frame <= 123
        ? interpolate(frame, [116, 123], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
          })
        : 1;

  const activeAct = frame < 60 ? 1 : frame < 120 ? 2 : 3;

  // Opening cinema fade-in (f=0..7) starting at 0.78 so frame 0 is dark-faded, not a dead flat frame
  const openingFadeOpacity = interpolate(frame, [0, 7], [0.78, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  // Gentle ambient light drift so frosted glass cards reveal live bokeh depth without flicker
  const orb1X = interpolate(frame, [0, durationInFrames - 1], [18, 34]);
  const orb2X = interpolate(frame, [0, durationInFrames - 1], [82, 66]);
  const orb3Y = interpolate(frame, [0, durationInFrames - 1], [72, 54]);

  const accentOrb = interpolateColors(
    Math.min(1, beat.kickImpulse * 0.7 + bands.subBass * 0.3),
    [0, 1],
    ["#38bdf8", "#f43f5e"]
  );
  const hudAccent = interpolateColors(
    Math.min(1, beat.impulse),
    [0, 1],
    ["#22d3ee", "#a855f7"]
  );

  // Act 1 physics & spectrum curve
  const act1Spring = spring({
    frame: Math.max(0, frame - 3),
    fps,
    config: { damping: 15, stiffness: 130 },
  });
  const act1Curve = buildCubicCurvePath(bars32, 956, 200, 14, 16, 14);
  const sinceHit =
    beat.framesSinceKick >= 0
      ? beat.framesSinceKick
      : Math.max(0, beat.framesSinceBeat);
  const shockProgress = Math.min(1, sinceHit / 13);
  const shockR = Math.round(78 + shockProgress * 102);
  const shockOpacity = Math.max(0.12, (1 - shockProgress) * 0.92);
  const shock2Progress = Math.min(1, ((sinceHit + 5) % 14) / 14);
  const shock2R = Math.round(72 + shock2Progress * 108);
  const shock2Opacity = Math.max(0.08, (1 - shock2Progress) * 0.55);
  const coreR = Math.round(48 + punch * 22 + bands.subBass * 12);
  const haloR = Math.round(coreR + 22 + beat.impulse * 18);
  const phaseSweep = Math.max(20, beat.beatPhase * 348);

  // Act 2 benchmark animation
  const act2Local = Math.max(0, frame - 60);
  const benchReveal = interpolate(act2Local, [2, 34], [0.15, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const benchCurve = buildPartialCubicPath(BENCH_CURVE_POINTS, benchReveal, 194);
  const speedupGaugeSweep = interpolate(act2Local, [4, 32], [30, 312], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  // Act 3 architecture finale animation (reaches 100% VERIFIED by f=142)
  const act3Local = Math.max(0, frame - 120);
  const verifySweep = interpolate(act3Local, [2, 22], [50, 354], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const verifyPct = Math.min(100, Math.round((verifySweep / 354) * 100));
  const act3Spring = spring({
    frame: Math.max(0, act3Local - 2),
    fps,
    config: { damping: 15, stiffness: 135 },
  });

  const act2Cards = [
    {
      badge: "STRIKES C + D + G - VULKAN WGSL",
      kpi: "11.59 FPS",
      sub: "VS 4.92 FPS OFFICIAL REMOTION",
      detail: "2.36x FASTER --GPU - ZERO .RGB24 TEMP FILES",
      borderCls: "border-cyan-400/35",
      pillBg: "bg-cyan-500/20",
      pillText: "text-cyan-300",
      accent: "#22d3ee",
      barA: { label: "REMOTION-RATTLE --GPU", val: "11.59 FPS", pct: 96 },
      barB: { label: "OFFICIAL REMOTION 4.0", val: "4.92 FPS", pct: 41 },
      delay: 4,
    },
    {
      badge: "WASM32 PLAYER + NATIVE ELF",
      kpi: "280.7 FPS",
      sub: "15.7 KB WASM - 2.49 MB ELF",
      detail: "410x SMALLER THAN 1.02 GB CHROME STACK",
      borderCls: "border-violet-400/35",
      pillBg: "bg-violet-500/20",
      pillText: "text-violet-300",
      accent: "#a78bfa",
      barA: { label: "WASM32 PLAYER SPEED", val: "280.7 FPS", pct: 95 },
      barB: { label: "ELF FOOTPRINT (2.49 MB)", val: "0.24% OF CHROME", pct: 12 },
      delay: 10,
    },
    {
      badge: "STRIKES A + E - C/AVX2 + FMA",
      kpi: "8.3 MS",
      sub: "123.8 BPM LOCKED - 18S STEREO WAV",
      detail: "37 BEATS - 30 KICKS - 180-DEG SHUTTER BLUR",
      borderCls: "border-rose-400/35",
      pillBg: "bg-rose-500/20",
      pillText: "text-rose-300",
      accent: "#fb7185",
      barA: { label: "AVX2+FMA DSP ANALYSIS", val: "7.7-8.3 MS", pct: 92 },
      barB: { label: "LIVE BEAT IMPULSE", val: `${Math.round(beat.impulse * 100)}%`, pct: Math.max(18, Math.round(beat.impulse * 100)) },
      delay: 16,
    },
  ];

  const bandRows = [
    { name: "SUB-BASS", val: bands.subBass, color: "#f43f5e" },
    { name: "LOW-MID", val: bands.lowMid, color: "#a855f7" },
    { name: "VOCAL", val: bands.vocalMid, color: "#22d3ee" },
    { name: "AIR", val: bands.presenceAir, color: "#34d399" },
  ];

  return (
    <AbsoluteFill className="bg-gradient-to-br from-[#040310] via-[#0c0724] to-[#041429] text-white">
      {frame === 0 ? (
        <Audio src={AUDIO_SRC} trimBefore={AUDIO_OFFSET_FRAMES} volume={0.5} />
      ) : null}

      {/* Subtle beat-reactive ambient radial light fields behind frosted glass */}
      <div
        className="absolute inset-0"
        style={{
          background: `radial-gradient(circle at ${orb1X.toFixed(1)}% 32%, rgba(139, 92, 246, ${(0.24 + beat.impulse * 0.14).toFixed(2)}), transparent 48%)`,
        }}
      />
      <div
        className="absolute inset-0"
        style={{
          background: `radial-gradient(circle at ${orb2X.toFixed(1)}% 64%, rgba(34, 211, 238, ${(0.2 + bands.lowMid * 0.12).toFixed(2)}), transparent 46%)`,
        }}
      />
      <div
        className="absolute inset-0"
        style={{
          background: `radial-gradient(circle at 52% ${orb3Y.toFixed(1)}%, rgba(244, 63, 94, ${(0.1 + beat.kickImpulse * 0.14).toFixed(2)}), transparent 40%)`,
        }}
      />

      {/* High-contrast multi-stop gradient light bars behind glass cards so backdrop-blur-lg is unmistakable */}
      <div
        className="absolute rounded-3xl"
        style={{
          top: 190,
          left: 260,
          width: 240,
          height: 620,
          opacity: 0.34,
          background: "linear-gradient(135deg, #7c3aed 0%, #2563eb 50%, #06b6d4 100%)",
        }}
      />
      <div
        className="absolute rounded-3xl"
        style={{
          top: 240,
          right: 250,
          width: 220,
          height: 580,
          opacity: 0.28,
          background: "linear-gradient(135deg, #f43f5e 0%, #a855f7 55%, #38bdf8 100%)",
        }}
      />

      {/* Master 1920x1080 Broadcast Frame (Safe Margin: 64px X, 44px Y) */}
      <div
        className="relative flex flex-col w-full h-full"
        style={{
          paddingLeft: 64,
          paddingRight: 64,
          paddingTop: 44,
          paddingBottom: 44,
          gap: 20,
        }}
      >
        {/* TOP PERSISTENT BROADCAST HUD BAR (84px) */}
        <div
          className="flex flex-row items-center justify-between px-8 rounded-2xl bg-slate-950/70 border border-white/15 backdrop-blur-lg shadow-2xl"
          style={{
            height: 84,
            boxShadow: "0 16px 40px rgba(0, 0, 0, 0.45)",
          }}
        >
          <div className="flex flex-row items-center gap-4">
            <div
              className="flex items-center justify-center rounded-xl shadow-lg"
              style={{
                width: 48,
                height: 48,
                background: "linear-gradient(135deg, #8b5cf6 0%, #06b6d4 100%)",
              }}
            >
              <svg width={30} height={30} viewBox="0 0 32 32">
                <path
                  d="M 6 25 C 6 11, 14 5, 26 8 C 22 14, 18 18, 26 25 Z"
                  fill="#ffffff"
                  fillOpacity={0.95}
                />
                <circle cx={13} cy={14} r={3.2} fill="#0f172a" />
              </svg>
            </div>
            <div className="flex flex-col gap-0.5">
              <div className="text-2xl font-extrabold tracking-wider text-white">
                REMOTION-RATTLE
              </div>
              <div className="text-xs font-bold tracking-widest text-cyan-300">
                THE IMPOSSIBLE ENGINE - ZERO-CHROMIUM VULKAN WGSL
              </div>
            </div>
          </div>

          {/* 3-Act Chapter Pills */}
          <div className="flex flex-row items-center gap-3">
            {[
              { id: 1, label: "01 HERO" },
              { id: 2, label: "02 BENCHMARKS" },
              { id: 3, label: "03 ARCHITECTURE" },
            ].map((act) => {
              const active = activeAct === act.id;
              return (
                <div
                  key={act.id}
                  className="px-4 py-2 rounded-full text-xs font-extrabold tracking-wider border"
                  style={{
                    background: active
                      ? "linear-gradient(90deg, rgba(139,92,246,0.75), rgba(6,182,212,0.75))"
                      : "rgba(255,255,255,0.06)",
                    borderColor: active
                      ? "rgba(255,255,255,0.45)"
                      : "rgba(255,255,255,0.12)",
                    color: active ? "#ffffff" : "#94a3b8",
                  }}
                >
                  {act.label}
                </div>
              );
            })}
          </div>

          {/* Live Beat + Render Telemetry Badges */}
          <div className="flex flex-row items-center gap-3">
            <div
              className="px-4 py-2 rounded-xl border text-xs font-extrabold"
              style={{
                backgroundColor: isImpact
                  ? "rgba(244, 63, 94, 0.28)"
                  : "rgba(34, 211, 238, 0.16)",
                borderColor: isImpact
                  ? "rgba(244, 63, 94, 0.7)"
                  : "rgba(34, 211, 238, 0.45)",
                color: isImpact ? "#fecdd3" : "#67e8f9",
              }}
            >
              {`${bpmText} BPM LOCKED`}
            </div>
            <div className="px-4 py-2 rounded-xl bg-white/10 border border-white/15 text-xs font-extrabold text-slate-100">
              {`BEAT ${String(beatNum).padStart(2, "0")}`}
            </div>
            <div className="px-4 py-2 rounded-xl bg-emerald-500/20 border border-emerald-400/40 text-xs font-extrabold text-emerald-300">
              1920x1080 GPU
            </div>
          </div>
        </div>

        {/* CENTER 3-ACT STAGE (720px exact) */}
        <div className="relative w-full" style={{ height: 720 }}>
          {/* ============================================================== */}
          {/* ACT 1 (f=0..60): REMOTION-RATTLE HERO REVEAL + PHYSICS REACTOR */}
          {/* ============================================================== */}
          {act1Opacity > 0.01 ? (
            <div
              className="absolute inset-0 grid grid-cols-12 gap-6"
              style={{ opacity: act1Opacity }}
            >
              {/* Left 7 Cols: Hero Identity + Proofs + Live Cubic Bezier FFT Curve */}
              <div
                className="col-span-7 flex flex-col justify-between p-8 rounded-3xl bg-slate-950/65 border border-white/15 backdrop-blur-lg shadow-2xl"
                style={{
                  height: 720,
                  boxShadow: "0 24px 56px rgba(0, 0, 0, 0.55)",
                  transform: `translateY(${interpolate(act1Spring, [0, 1], [18, 0]).toFixed(1)}px)`,
                }}
              >
                <div className="flex flex-col gap-4">
                  <div className="flex flex-row items-center justify-between">
                    <div
                      className="px-4 py-1.5 rounded-full text-xs font-extrabold tracking-widest border border-violet-400/40 text-violet-200"
                      style={{
                        background:
                          "linear-gradient(90deg, rgba(139,92,246,0.35), rgba(6,182,212,0.28))",
                      }}
                    >
                      ACT 01 - ZERO-CHROMIUM NATIVE VIDEO ENGINE
                    </div>
                    <div className="px-3.5 py-1.5 rounded-full bg-white/10 border border-white/15 text-xs font-bold text-cyan-200">
                      VULKAN WGSL SPIR-V
                    </div>
                  </div>

                  <div className="flex flex-col gap-2 mt-1">
                    <div
                      className="font-extrabold tracking-tight text-white"
                      style={{ fontSize: 64, lineHeight: 1.08 }}
                    >
                      REMOTION-RATTLE
                    </div>
                    <div
                      className="font-bold tracking-wide text-cyan-300"
                      style={{ fontSize: 22 }}
                    >
                      PROGRAMMATIC VIDEO AT NATIVE GPU + FORMAL PROOF SPEED
                    </div>
                  </div>

                  {/* 3 Verified Proof Pill Cards */}
                  <div className="grid grid-cols-3 gap-4 mt-2">
                    <div className="flex flex-col justify-between p-4 rounded-2xl bg-emerald-950/50 border border-emerald-400/35">
                      <div className="text-xs font-bold text-emerald-300">
                        ANTT PROOFS
                      </div>
                      <div className="text-3xl font-extrabold text-white mt-1">
                        502 / 502
                      </div>
                      <div className="text-xs font-semibold text-slate-300 mt-1">
                        9/9 PROJECTS --NO-CACHE
                      </div>
                    </div>

                    <div className="flex flex-col justify-between p-4 rounded-2xl bg-violet-950/50 border border-violet-400/35">
                      <div className="text-xs font-bold text-violet-300">
                        PROOF SOUNDNESS
                      </div>
                      <div className="text-3xl font-extrabold text-white mt-1">
                        0 HOLES
                      </div>
                      <div className="text-xs font-semibold text-slate-300 mt-1">
                        0 REJECTED - 0 AXIOMS
                      </div>
                    </div>

                    <div className="flex flex-col justify-between p-4 rounded-2xl bg-cyan-950/50 border border-cyan-400/35">
                      <div className="text-xs font-bold text-cyan-300">
                        BROWSER OVERHEAD
                      </div>
                      <div className="text-3xl font-extrabold text-white mt-1">
                        0 CHROME
                      </div>
                      <div className="text-xs font-semibold text-slate-300 mt-1">
                        TAILWIND + GRID + SVG
                      </div>
                    </div>
                  </div>
                  {/* Compact Capability Strip for balanced vertical rhythm */}
                  <div className="flex flex-row items-center justify-between px-4 py-2.5 rounded-xl bg-white/5 border border-white/10 mt-1">
                    <div className="text-xs font-extrabold tracking-wider text-cyan-300">
                      TAILWIND + 12-COL GRID + BACKDROP-BLUR + CUBIC SVG
                    </div>
                    <div className="text-xs font-bold text-slate-300">
                      C/AVX2 AUDIO + VULKAN WGSL
                    </div>
                  </div>
                </div>

                {/* Live Cubic-Bezier Audio Spectrum Curve */}
                <div className="flex flex-col gap-2 pt-3 border-t border-white/10">
                  <div className="flex flex-row items-center justify-between">
                    <div className="text-xs font-bold tracking-wider text-slate-300">
                      LIVE CUBIC-BEZIER HARMONIC ENVELOPE (AVX2 FFT)
                    </div>
                    <div className="text-xs font-bold text-cyan-300">
                      {`DOMINANT ${Math.round(bands.dominantFreqHz)} HZ`}
                    </div>
                  </div>
                  <svg width={956} height={200} viewBox="0 0 956 200">
                    <line
                      x1={14}
                      y1={48}
                      x2={942}
                      y2={48}
                      stroke="#ffffff"
                      strokeOpacity={0.1}
                      strokeWidth={1}
                    />
                    <line
                      x1={14}
                      y1={114}
                      x2={942}
                      y2={114}
                      stroke="#ffffff"
                      strokeOpacity={0.1}
                      strokeWidth={1}
                    />
                    <path d={act1Curve.areaD} fill="#8b5cf6" fillOpacity={0.28} />
                    <path
                      d={act1Curve.strokeD}
                      fill="none"
                      stroke="#22d3ee"
                      strokeWidth={4}
                    />
                  </svg>
                </div>
              </div>

              {/* Right 5 Cols: Kick-Synced Physics Shockwave Reactor */}
              <div
                className="col-span-5 flex flex-col justify-between p-7 rounded-3xl bg-slate-950/65 border border-white/15 backdrop-blur-lg shadow-2xl"
                style={{
                  height: 720,
                  boxShadow: "0 24px 56px rgba(0, 0, 0, 0.55)",
                }}
              >
                <div className="flex flex-row items-center justify-between">
                  <div className="flex flex-row items-center gap-2.5">
                    <div
                      className="rounded-full"
                      style={{
                        width: 12,
                        height: 12,
                        backgroundColor: isImpact ? "#f43f5e" : "#22d3ee",
                      }}
                    />
                    <div className="text-sm font-extrabold tracking-wider text-white">
                      KICK-SYNCED SHOCKWAVE
                    </div>
                  </div>
                  <div
                    className="px-3.5 py-1.5 rounded-full text-xs font-extrabold"
                    style={{
                      backgroundColor: isImpact
                        ? "rgba(244, 63, 94, 0.28)"
                        : "rgba(34, 211, 238, 0.16)",
                      color: isImpact ? "#fecdd3" : "#67e8f9",
                    }}
                  >
                    {beat.isKick
                      ? "KICK LOCK 1.00"
                      : `SPRING ${punch.toFixed(2)}x`}
                  </div>
                </div>

                {/* SVG Reactor Stage */}
                <div
                  className="flex items-center justify-center"
                  style={{ height: 390 }}
                >
                  <svg width={620} height={390} viewBox="0 0 620 390">
                    {/* Reference orbit */}
                    <circle
                      cx={310}
                      cy={195}
                      r={148}
                      fill="none"
                      stroke="rgba(148,163,184,0.22)"
                      strokeWidth={2.5}
                    />
                    {/* Beat phase arc */}
                    <path
                      d={buildArcPath(310, 195, 148, phaseSweep)}
                      fill="none"
                      stroke={hudAccent}
                      strokeWidth={7}
                    />
                    {/* Primary shockwave */}
                    <circle
                      cx={310}
                      cy={195}
                      r={shockR}
                      fill="none"
                      stroke={accentOrb}
                      strokeOpacity={shockOpacity}
                      strokeWidth={Math.max(2, Math.round(7 - shockProgress * 4))}
                    />
                    {/* Secondary harmonic ripple */}
                    <circle
                      cx={310}
                      cy={195}
                      r={shock2R}
                      fill="none"
                      stroke="#38bdf8"
                      strokeOpacity={shock2Opacity}
                      strokeWidth={2.5}
                    />
                    {/* Outer halo */}
                    <circle
                      cx={310}
                      cy={195}
                      r={haloR}
                      fill={accentOrb}
                      fillOpacity={0.2 + beat.impulse * 0.18}
                    />
                    {/* Core orb */}
                    <circle
                      cx={310}
                      cy={195}
                      r={coreR}
                      fill={accentOrb}
                      fillOpacity={0.94}
                    />
                    {/* Specular center */}
                    <circle
                      cx={310}
                      cy={195}
                      r={Math.max(18, Math.round(coreR * 0.44))}
                      fill="#ffffff"
                      fillOpacity={0.72 + punch * 0.22}
                    />
                    {/* HUD crosshair rails */}
                    <line
                      x1={42}
                      y1={195}
                      x2={140}
                      y2={195}
                      stroke="rgba(148,163,184,0.32)"
                      strokeWidth={2}
                    />
                    <line
                      x1={480}
                      y1={195}
                      x2={578}
                      y2={195}
                      stroke="rgba(148,163,184,0.32)"
                      strokeWidth={2}
                    />
                    <circle cx={42} cy={195} r={5} fill="#22d3ee" />
                    <circle cx={578} cy={195} r={5} fill="#f43f5e" />
                  </svg>
                </div>

                {/* 4-Band Physical Audio Energy Meters */}
                <div className="flex flex-col gap-3 p-4 rounded-2xl bg-white/5 border border-white/10">
                  <div className="flex flex-row items-center justify-between">
                    <div className="text-xs font-extrabold tracking-wider text-slate-300">
                      4-BAND ENERGY - USEAUDIOBANDS()
                    </div>
                    <div className="text-xs font-bold text-emerald-300">
                      {`PHASE ${beat.beatPhase.toFixed(2)}`}
                    </div>
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    {bandRows.map((b) => {
                      const pct = Math.max(8, Math.round(b.val * 100));
                      return (
                        <div key={b.name} className="flex flex-col gap-1.5">
                          <div className="flex flex-row items-center justify-between">
                            <div className="text-xs font-bold text-slate-200">
                              {b.name}
                            </div>
                            <div className="text-xs font-extrabold text-white">
                              {`${pct}%`}
                            </div>
                          </div>
                          <div
                            className="w-full rounded-full bg-white/10"
                            style={{ height: 10 }}
                          >
                            <div
                              className="rounded-full"
                              style={{
                                width: `${pct}%`,
                                height: 10,
                                backgroundColor: b.color,
                              }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            </div>
          ) : null}

          {/* ============================================================== */}
          {/* ACT 2 (f=60..120): BENCHMARK WAR ROOM (3-COL GRID + CURVE)     */}
          {/* ============================================================== */}
          {act2Opacity > 0.01 ? (
            <div
              className="absolute inset-0 flex flex-col justify-between"
              style={{ opacity: act2Opacity, gap: 22 }}
            >
              {/* Top Row: 3-Column Tailwind CSS Grid Bento Cards (396px) */}
              <div className="grid grid-cols-3 gap-6" style={{ height: 396 }}>
                {act2Cards.map((c) => {
                  const cs = spring({
                    frame: Math.max(0, act2Local - c.delay),
                    fps,
                    config: { damping: 16, stiffness: 145 },
                  });
                  const barScale = interpolate(cs, [0, 1], [0.25, 1]);
                  return (
                    <div
                      key={c.badge}
                      className={`flex flex-col justify-between p-7 rounded-3xl bg-slate-950/68 border ${c.borderCls} backdrop-blur-lg shadow-2xl`}
                      style={{
                        height: 396,
                        boxShadow: "0 20px 48px rgba(0, 0, 0, 0.5)",
                        transform: `translateY(${interpolate(cs, [0, 1], [16, 0]).toFixed(1)}px)`,
                      }}
                    >
                      <div className="flex flex-col gap-3">
                        <div className="flex flex-row items-center justify-between">
                          <div
                            className={`px-3.5 py-1.5 rounded-full text-xs font-extrabold ${c.pillBg} ${c.pillText}`}
                          >
                            {c.badge}
                          </div>
                        </div>
                        <div
                          className="font-extrabold text-white tracking-tight mt-1"
                          style={{ fontSize: 52, lineHeight: 1.05 }}
                        >
                          {c.kpi}
                        </div>
                        <div className="text-sm font-bold text-slate-200">
                          {c.sub}
                        </div>
                        <div className="text-xs font-semibold text-slate-400">
                          {c.detail}
                        </div>
                      </div>

                      {/* Dual Verified Benchmark Bars */}
                      <div className="flex flex-col gap-3 pt-3 border-t border-white/10">
                        <div className="flex flex-col gap-1.5">
                          <div className="flex flex-row items-center justify-between">
                            <div className="text-xs font-bold text-slate-300">
                              {c.barA.label}
                            </div>
                            <div className="text-xs font-extrabold text-white">
                              {c.barA.val}
                            </div>
                          </div>
                          <div
                            className="w-full rounded-full bg-white/10"
                            style={{ height: 12 }}
                          >
                            <div
                              className="rounded-full"
                              style={{
                                width: `${Math.round(c.barA.pct * barScale)}%`,
                                height: 12,
                                background: `linear-gradient(90deg, ${c.accent}, #ffffff)`,
                              }}
                            />
                          </div>
                        </div>

                        <div className="flex flex-col gap-1.5">
                          <div className="flex flex-row items-center justify-between">
                            <div className="text-xs font-bold text-slate-400">
                              {c.barB.label}
                            </div>
                            <div className="text-xs font-bold text-slate-300">
                              {c.barB.val}
                            </div>
                          </div>
                          <div
                            className="w-full rounded-full bg-white/10"
                            style={{ height: 10 }}
                          >
                            <div
                              className="rounded-full"
                              style={{
                                width: `${Math.max(8, Math.round(c.barB.pct * barScale))}%`,
                                height: 10,
                                backgroundColor: "rgba(148, 163, 184, 0.7)",
                              }}
                            />
                          </div>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>

              {/* Bottom Row: 12-Col Throughput Curve + Beat-Synced Speedup Gauge (302px) */}
              <div className="grid grid-cols-12 gap-6" style={{ height: 302 }}>
                <div
                  className="col-span-8 flex flex-col justify-between p-6 rounded-3xl bg-slate-950/68 border border-white/15 backdrop-blur-lg shadow-2xl"
                  style={{
                    height: 302,
                    boxShadow: "0 20px 48px rgba(0, 0, 0, 0.5)",
                  }}
                >
                  <div className="flex flex-row items-center justify-between">
                    <div className="flex flex-col gap-0.5">
                      <div className="text-xs font-extrabold tracking-widest text-cyan-300">
                        ACT 02 - BENCHMARK WAR ROOM (540-FRAME 720P CINEMA)
                      </div>
                      <div className="text-base font-extrabold text-white">
                        SERIAL 1.51 / -C 4 3.33 / REMOTION 4.92 / --GPU 11.59 FPS
                      </div>
                    </div>
                    <div className="px-4 py-1.5 rounded-full bg-emerald-500/20 border border-emerald-400/40 text-xs font-extrabold text-emerald-300">
                      7.68x VS SERIAL
                    </div>
                  </div>

                  <svg width={1100} height={206} viewBox="0 0 1100 206">
                    <line
                      x1={24}
                      y1={42}
                      x2={1080}
                      y2={42}
                      stroke="#ffffff"
                      strokeOpacity={0.1}
                      strokeWidth={1}
                    />
                    <line
                      x1={24}
                      y1={108}
                      x2={1080}
                      y2={108}
                      stroke="#ffffff"
                      strokeOpacity={0.1}
                      strokeWidth={1}
                    />
                    <line
                      x1={24}
                      y1={174}
                      x2={1080}
                      y2={174}
                      stroke="#ffffff"
                      strokeOpacity={0.1}
                      strokeWidth={1}
                    />
                    <path d={benchCurve.areaD} fill="#8b5cf6" fillOpacity={0.26} />
                    <path
                      d={benchCurve.strokeD}
                      fill="none"
                      stroke="#22d3ee"
                      strokeWidth={5}
                    />
                    <circle
                      cx={benchCurve.head[0]}
                      cy={benchCurve.head[1]}
                      r={14 + beat.impulse * 5}
                      fill="#22d3ee"
                      fillOpacity={0.28}
                    />
                    <circle
                      cx={benchCurve.head[0]}
                      cy={benchCurve.head[1]}
                      r={7}
                      fill="#ffffff"
                      stroke="#22d3ee"
                      strokeWidth={3}
                    />
                  </svg>
                </div>

                <div
                  className="col-span-4 flex flex-row items-center justify-between px-7 py-6 rounded-3xl bg-gradient-to-br from-violet-950/75 via-slate-950/75 to-cyan-950/75 border border-cyan-400/35 backdrop-blur-lg shadow-2xl"
                  style={{
                    height: 302,
                    boxShadow: "0 20px 48px rgba(0, 0, 0, 0.5)",
                  }}
                >
                  <div className="flex flex-col gap-3" style={{ width: 290 }}>
                    <div className="text-xs font-extrabold tracking-widest text-cyan-300">
                      HEAD-TO-HEAD WIN
                    </div>
                    <div className="text-4xl font-extrabold text-white">
                      2.36x FASTER
                    </div>
                    <div className="text-sm font-bold text-slate-200">
                      VULKAN WGSL VS CHROME
                    </div>
                    <div className="px-3.5 py-2 rounded-xl bg-white/10 border border-white/15 text-xs font-bold text-emerald-300">
                      BIT-EXACT SHA-256
                    </div>
                  </div>

                  <div className="relative flex items-center justify-center w-[210px] h-[210px]">
                    <svg width={210} height={210} viewBox="0 0 210 210">
                      <circle
                        cx={105}
                        cy={105}
                        r={82}
                        fill="none"
                        stroke="#ffffff"
                        strokeOpacity={0.14}
                        strokeWidth={14}
                      />
                      <path
                        d={buildArcPath(105, 105, 82, speedupGaugeSweep)}
                        fill="none"
                        stroke={hudAccent}
                        strokeWidth={14}
                      />
                      <circle
                        cx={105}
                        cy={105}
                        r={60}
                        fill="#0b1024"
                        fillOpacity={0.82}
                      />
                    </svg>
                    <div className="absolute inset-0 flex flex-col items-center justify-center">
                      <div className="text-4xl font-extrabold text-white">
                        2.36x
                      </div>
                      <div className="text-xs font-bold text-cyan-300">
                        VS CHROME
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          ) : null}

          {/* ============================================================== */}
          {/* ACT 3 (f=120..180): ALL-IN-ONE ARCHITECTURE FINALE             */}
          {/* ============================================================== */}
          {act3Opacity > 0.01 ? (
            <div
              className="absolute inset-0 grid grid-cols-12 gap-6"
              style={{ opacity: act3Opacity }}
            >
              {/* Left 5 Cols: Giant Circular SVG Verification Arc Gauge (100% VERIFIED) */}
              <div
                className="col-span-5 flex flex-col items-center justify-between p-8 rounded-3xl bg-gradient-to-br from-emerald-950/70 via-slate-950/75 to-cyan-950/70 border border-emerald-400/35 backdrop-blur-lg shadow-2xl"
                style={{
                  height: 720,
                  boxShadow: "0 24px 56px rgba(0, 0, 0, 0.55)",
                  transform: `translateY(${interpolate(act3Spring, [0, 1], [16, 0]).toFixed(1)}px)`,
                }}
              >
                <div className="flex flex-row items-center justify-between w-full">
                  <div className="px-4 py-1.5 rounded-full bg-emerald-500/20 border border-emerald-400/40 text-xs font-extrabold text-emerald-300">
                    ACT 03 - ARCHITECTURE FINALE
                  </div>
                  <div className="text-xs font-bold text-slate-300">
                    ANTT + BROADCAST
                  </div>
                </div>

                {/* Large Circular Arc Gauge */}
                <div className="relative flex items-center justify-center w-[420px] h-[420px]">
                  <svg width={420} height={420} viewBox="0 0 420 420">
                    {/* Beat-reactive outer pulse ring */}
                    <circle
                      cx={210}
                      cy={210}
                      r={Math.round(188 + beat.impulse * 12)}
                      fill="none"
                      stroke="#34d399"
                      strokeOpacity={0.22 + beat.impulse * 0.25}
                      strokeWidth={3}
                    />
                    {/* Track circle */}
                    <circle
                      cx={210}
                      cy={210}
                      r={160}
                      fill="none"
                      stroke="#ffffff"
                      strokeOpacity={0.12}
                      strokeWidth={22}
                    />
                    {/* Primary 100% emerald arc */}
                    <path
                      d={buildArcPath(210, 210, 160, verifySweep)}
                      fill="none"
                      stroke="#34d399"
                      strokeWidth={22}
                    />
                    {/* Inner cyan beat-phase arc */}
                    <path
                      d={buildArcPath(210, 210, 134, phaseSweep)}
                      fill="none"
                      stroke="#22d3ee"
                      strokeWidth={6}
                    />
                    {/* Solid glass core behind text */}
                    <circle
                      cx={210}
                      cy={210}
                      r={120}
                      fill="#071120"
                      fillOpacity={0.86}
                    />
                  </svg>
                  <div className="absolute inset-0 flex flex-col items-center justify-center gap-1">
                    <div
                      className="font-extrabold text-white"
                      style={{ fontSize: 64, lineHeight: 1.0 }}
                    >
                      {`${verifyPct}%`}
                    </div>
                    <div className="text-xl font-extrabold tracking-widest text-emerald-300">
                      VERIFIED
                    </div>
                    <div className="text-xs font-bold text-slate-300 mt-1">
                      502 PROOFS - 0 HOLES
                    </div>
                  </div>
                </div>

                <div className="w-full px-5 py-3.5 rounded-2xl bg-white/10 border border-white/15 text-center text-sm font-extrabold text-white">
                  SINGLE 2.49 MB ELF + VULKAN WGSL + AVX2 DSP
                </div>
              </div>

              {/* Right 7 Cols: AI Video Director + Studio v6 + 4K UHD Ready */}
              <div
                className="col-span-7 flex flex-col justify-between"
                style={{ height: 720, gap: 22 }}
              >
                {/* Top Card: AI Video Director + MCP Self-Healing */}
                <div
                  className="flex flex-col justify-between p-7 rounded-3xl bg-slate-950/68 border border-violet-400/35 backdrop-blur-lg shadow-2xl"
                  style={{
                    height: 368,
                    boxShadow: "0 20px 48px rgba(0, 0, 0, 0.5)",
                  }}
                >
                  <div className="flex flex-row items-center justify-between">
                    <div className="px-4 py-1.5 rounded-full bg-violet-500/20 border border-violet-400/40 text-xs font-extrabold text-violet-300">
                      STRIKE F - AI VIDEO DIRECTOR + MCP SERVER
                    </div>
                    <div className="px-4 py-1.5 rounded-full bg-emerald-500/20 border border-emerald-400/40 text-xs font-extrabold text-emerald-300">
                      BROADCAST READY GRADE A / A+
                    </div>
                  </div>

                  <div className="flex flex-row items-end justify-between my-2">
                    <div className="flex flex-col gap-1.5">
                      <div
                        className="font-extrabold text-white"
                        style={{ fontSize: 54, lineHeight: 1.05 }}
                      >
                        92.8 - 100.0 / 100
                      </div>
                      <div className="text-base font-bold text-cyan-300">
                        AUTONOMOUS SELF-HEAL: 60.0 (D) TO 99.7 (A+) IN 2 PASSES
                      </div>
                    </div>
                  </div>

                  <div className="grid grid-cols-4 gap-3 pt-3 border-t border-white/10">
                    {[
                      { k: "LUMINANCE", v: "100 / 100", cls: "text-emerald-300" },
                      { k: "WCAG CONTRAST", v: "100 / 100", cls: "text-cyan-300" },
                      { k: "EBU R128 AUDIO", v: "-19.8 LUFS", cls: "text-violet-300" },
                      { k: "MCP TOOLS", v: "9 JSON-RPC", cls: "text-rose-300" },
                    ].map((chip) => (
                      <div
                        key={chip.k}
                        className="flex flex-col gap-1 p-3.5 rounded-2xl bg-white/5 border border-white/10"
                      >
                        <div className="text-xs font-bold text-slate-400">
                          {chip.k}
                        </div>
                        <div className={`text-lg font-extrabold ${chip.cls}`}>
                          {chip.v}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>

                {/* Bottom 2-Col Grid: Studio v6 + 4K UHD Ready */}
                <div className="grid grid-cols-2 gap-6" style={{ height: 330 }}>
                  <div
                    className="flex flex-col justify-between p-7 rounded-3xl bg-slate-950/68 border border-cyan-400/35 backdrop-blur-lg shadow-2xl"
                    style={{
                      height: 330,
                      boxShadow: "0 20px 48px rgba(0, 0, 0, 0.5)",
                    }}
                  >
                    <div className="flex flex-col gap-3">
                      <div className="px-3.5 py-1.5 rounded-full bg-cyan-500/20 text-cyan-300 text-xs font-extrabold self-start">
                        STRIKE H - STUDIO V6 LIVE IDE
                      </div>
                      <div className="text-4xl font-extrabold text-white">
                        37.6 MS GPU
                      </div>
                      <div className="text-sm font-bold text-slate-200">
                        LIVE VULKAN PREVIEW + AVX2 BEAT OVERLAY
                      </div>
                    </div>
                    <div className="flex flex-col gap-2 pt-3 border-t border-white/10">
                      <div className="text-xs font-bold text-emerald-300">
                        1-CLICK AI DIRECTOR SELF-HEAL DRAWER
                      </div>
                      <div className="text-xs font-semibold text-slate-400">
                        46/46 SECURITY ASSERTIONS VERIFIED
                      </div>
                    </div>
                  </div>

                  <div
                    className="flex flex-col justify-between p-7 rounded-3xl bg-slate-950/68 border border-fuchsia-400/35 backdrop-blur-lg shadow-2xl"
                    style={{
                      height: 330,
                      boxShadow: "0 20px 48px rgba(0, 0, 0, 0.5)",
                    }}
                  >
                    <div className="flex flex-col gap-3">
                      <div className="px-3.5 py-1.5 rounded-full bg-fuchsia-500/20 text-fuchsia-300 text-xs font-extrabold self-start">
                        STRIKE G - 4K UHD PIPELINE
                      </div>
                      <div className="text-4xl font-extrabold text-white">
                        4K UHD READY
                      </div>
                      <div className="text-sm font-bold text-slate-200">
                        3840x2160 BIT-EXACT VULKAN SPIR-V
                      </div>
                    </div>
                    <div className="flex flex-col gap-2 pt-3 border-t border-white/10">
                      <div className="text-xs font-bold text-cyan-300">
                        REMOTION-RATTLE RENDER --GPU
                      </div>
                      <div className="text-xs font-semibold text-slate-400">
                        H.264 + AAC STEREO - ZERO TEMP .RGB24
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          ) : null}
        </div>

        {/* BOTTOM PERSISTENT 32-BAND LIVE FFT SPECTRUM DOCK (148px) */}
        <div
          className="flex flex-col justify-between px-8 py-4 rounded-3xl bg-slate-950/70 border border-white/15 backdrop-blur-lg shadow-2xl"
          style={{
            height: 148,
            boxShadow: "0 16px 40px rgba(0, 0, 0, 0.45)",
          }}
        >
          <div className="flex flex-row items-center justify-between">
            <div className="text-xs font-extrabold tracking-widest text-slate-200">
              32-BAND LIVE AVX2 FFT SPECTRUM - VISUALIZEAUDIO() + USEBEATIMPULSE()
            </div>
            <div className="text-xs font-bold text-slate-300">
              {`PEAK ${Math.round(bands.dominantFreqHz)} HZ - RMS ${Math.round(bands.rms * 100)}% - LUFS -19.8 - FRAME ${String(frame).padStart(3, "0")}/${durationInFrames}`}
            </div>
          </div>

          <div
            className="flex flex-row items-end justify-between w-full"
            style={{ height: 92 }}
          >
            {bars32.map((val, idx) => {
              const barH = Math.max(10, Math.round(val * 88));
              const t = idx / 31;
              const barColor =
                t < 0.33
                  ? interpolateColors(t / 0.33, [0, 1], ["#f43f5e", "#a855f7"])
                  : t < 0.66
                    ? interpolateColors(
                        (t - 0.33) / 0.33,
                        [0, 1],
                        ["#a855f7", "#22d3ee"]
                      )
                    : interpolateColors(
                        (t - 0.66) / 0.34,
                        [0, 1],
                        ["#22d3ee", "#34d399"]
                      );
              return (
                <div
                  key={idx}
                  className="rounded-t-md"
                  style={{
                    width: 42,
                    height: barH,
                    backgroundColor: barColor,
                    opacity: 0.8 + val * 0.2,
                  }}
                />
              );
            })}
          </div>
        </div>
      </div>

      {/* Smooth broadcast opening fade overlay (f=0..7) */}
      {openingFadeOpacity > 0.01 ? (
        <div
          className="absolute inset-0"
          style={{
            backgroundColor: "#040310",
            opacity: openingFadeOpacity,
          }}
        />
      ) : null}
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="ImpossibleEngine1080p"
    component={ImpossibleEngine1080p}
    durationInFrames={180}
    fps={30}
    width={1920}
    height={1080}
  />
);

registerRoot(Root);
export default ImpossibleEngine1080p;
