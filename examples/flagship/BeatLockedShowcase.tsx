import React from "react";
import {
  AbsoluteFill,
  Audio,
  Composition,
  interpolate,
  interpolateColors,
  registerRoot,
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
// Align frame 0 with frame 114 (3.80s) of eleven_v3_score.wav so the full 124 BPM
// kick + synth drop drives every single frame and frame 45 catches an exact kick impact.
const AUDIO_OFFSET_FRAMES = 114;

function dbScale(mag: number, minDb = -62, maxDb = -10): number {
  const db = 20 * Math.log10(Math.max(1e-5, mag));
  const norm = (db - minDb) / (maxDb - minDb);
  return Math.max(0.05, Math.min(1, norm));
}

function buildSpectrumCurvePath(
  bars: number[],
  width: number,
  height: number,
  padX = 14,
  padBottom = 10
) {
  const n = bars.length;
  const usableW = width - padX * 2;
  const usableH = height - padBottom - 16;
  const pts: Array<[number, number]> = bars.map((v, i) => {
    const x = padX + (i / Math.max(1, n - 1)) * usableW;
    const y = height - padBottom - v * usableH;
    return [x, y];
  });
  if (pts.length < 2) return { strokeD: "", areaD: "" };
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
  return { strokeD, areaD };
}

function buildArcPath(cx: number, cy: number, r: number, sweepDeg: number) {
  const clamped = Math.max(4, Math.min(354, sweepDeg));
  const startRad = -Math.PI / 2;
  const endRad = startRad + (clamped * Math.PI) / 180;
  const x0 = cx + r * Math.cos(startRad);
  const y0 = cy + r * Math.sin(startRad);
  const x1 = cx + r * Math.cos(endRad);
  const y1 = cy + r * Math.sin(endRad);
  const largeArc = clamped > 180 ? 1 : 0;
  return `M ${x0.toFixed(1)} ${y0.toFixed(1)} A ${r} ${r} 0 ${largeArc} 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`;
}

export const BeatLockedShowcase: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const audioFrame = frame + AUDIO_OFFSET_FRAMES;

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
    config: { damping: 11, stiffness: 210, mass: 0.72 },
  });

  // 128-bin linear FFT from @remotion/media-utils visualizeAudio() for crisp harmonic resolution
  const rawSpectrum = visualizeAudio({
    fps,
    frame: audioFrame,
    audioData,
    numberOfSamples: 128,
    smoothing: true,
  });

  // Studio +3 dB/octave pink-spectrum tilt across 32 log-spaced bands (40 Hz -> 12 kHz)
  const bars32: number[] = [];
  for (let i = 0; i < 32; i++) {
    const t = i / 31;
    // Log-spaced bin mapping over bins 0..72 (0 Hz .. 12.4 kHz at 44.1kHz)
    const bStart = Math.floor(Math.pow(t, 1.85) * 68);
    const bEnd = Math.max(bStart + 1, Math.floor(Math.pow(Math.min(1, (i + 1) / 31), 1.85) * 68));
    let peakMag = 0;
    for (let b = bStart; b < Math.min(128, bEnd); b++) {
      if (rawSpectrum[b] > peakMag) peakMag = rawSpectrum[b];
    }
    // Studio pink-noise tilt (+3 dB/octave compensation)
    const pinkTilt = Math.pow(1 + i * 0.65, 0.88);
    const baseVal = dbScale(peakMag * pinkTilt, -60, -13);
    const beatBoost = i < 8 ? 1 + beat.kickImpulse * 0.18 : 1 + beat.impulse * 0.12;
    bars32.push(Math.min(1, baseVal * beatBoost));
  }

  const { strokeD, areaD } = buildSpectrumCurvePath(bars32, 620, 118);

  // Beat-locked orb & shockwave ring geometry
  const punch = Math.max(0, Math.min(1.25, springPunch));
  const orbCoreR = Math.round(40 + punch * 18 + bands.subBass * 10);
  const orbHaloR = Math.round(orbCoreR + 18 + beat.impulse * 16);
  // Shockwave blasts outward over 12 frames from every kick/beat impact
  const sinceHit = beat.framesSinceKick >= 0 ? beat.framesSinceKick : Math.max(0, beat.framesSinceBeat);
  const shockProgress = Math.min(1, sinceHit / 13);
  const shockR = Math.round(62 + shockProgress * 82);
  const shockOpacity = Math.max(0.12, (1 - shockProgress) * 0.95);
  const shock2Progress = Math.min(1, ((sinceHit + 5) % 14) / 14);
  const shock2R = Math.round(58 + shock2Progress * 88);
  const shock2Opacity = Math.max(0.08, (1 - shock2Progress) * 0.55);
  const phaseSweep = Math.max(18, beat.beatPhase * 348);

  const orbColor = interpolateColors(
    Math.min(1, beat.kickImpulse * 0.75 + bands.subBass * 0.25),
    [0, 1],
    ["#38bdf8", "#f43f5e"]
  );
  const hudAccent = interpolateColors(
    Math.min(1, beat.impulse),
    [0, 1],
    ["#22d3ee", "#a855f7"]
  );

  const bgOrbX = interpolate(frame, [0, durationInFrames - 1], [24, 38]);
  const bgOrb2X = interpolate(frame, [0, durationInFrames - 1], [78, 62]);

  const bandRows = [
    {
      name: "SUB-BASS",
      range: "20-120 HZ",
      val: bands.subBass,
      color: "#f43f5e",
      pillCls: "bg-rose-500/20 text-rose-300",
    },
    {
      name: "LOW-MID",
      range: "120-400 HZ",
      val: bands.lowMid,
      color: "#a855f7",
      pillCls: "bg-purple-500/20 text-purple-300",
    },
    {
      name: "VOCAL-MID",
      range: "400-3.4 KHZ",
      val: bands.vocalMid,
      color: "#22d3ee",
      pillCls: "bg-cyan-500/20 text-cyan-300",
    },
    {
      name: "PRESENCE AIR",
      range: "3.4-16 KHZ",
      val: bands.presenceAir,
      color: "#34d399",
      pillCls: "bg-emerald-500/20 text-emerald-300",
    },
  ];

  const isImpact = beat.isBeat || beat.isKick || beat.impulse > 0.72;
  const bpmText = audioData ? audioData.bpm.toFixed(1) : "124.0";
  const beatNum = Math.max(1, beat.beatIndex + 1);

  return (
    <AbsoluteFill className="bg-gradient-to-br from-[#050312] via-[#100729] to-[#04152b] text-white">
      <Audio src={AUDIO_SRC} trimBefore={AUDIO_OFFSET_FRAMES} volume={1.0} />

      {/* Beat-reactive ambient radial light fields behind frosted glass */}
      <div
        className="absolute inset-0"
        style={{
          background: `radial-gradient(circle at ${bgOrbX.toFixed(1)}% 38%, rgba(168, 85, 247, ${(0.28 + beat.impulse * 0.32).toFixed(2)}), transparent 48%)`,
        }}
      />
      <div
        className="absolute inset-0"
        style={{
          background: `radial-gradient(circle at ${bgOrb2X.toFixed(1)}% 66%, rgba(34, 211, 238, ${(0.22 + bands.lowMid * 0.25).toFixed(2)}), transparent 46%)`,
        }}
      />
      <div
        className="absolute inset-0"
        style={{
          background: `radial-gradient(circle at 36% 44%, rgba(244, 63, 94, ${(0.08 + beat.kickImpulse * 0.34).toFixed(2)}), transparent 36%)`,
        }}
      />

      {/* Main Layout Container */}
      <div className="flex flex-col w-full h-full px-8 py-6 gap-4">
        {/* TOP HUD HEADER */}
        <div className="flex flex-row items-center justify-between px-5 py-3 rounded-2xl bg-slate-950/60 border border-white/15 backdrop-blur-md">
          <div className="flex flex-row items-center gap-4">
            <div
              className="px-3 py-1 rounded-full text-xs font-bold tracking-wider"
              style={{
                backgroundColor: isImpact ? "#f43f5e" : "#8b5cf6",
                color: "#ffffff",
              }}
            >
              STRIKE E AV-SYNC
            </div>
            <div className="flex flex-col">
              <div className="text-xl font-extrabold tracking-tight text-white">
                BEAT-LOCKED AUDIO CHOREOGRAPHY
              </div>
              <div className="text-xs font-semibold tracking-wider text-slate-400">
                NATIVE C/AVX2 FFT + ZERO-CHROMIUM TSX HOOKS
              </div>
            </div>
          </div>

          <div className="flex flex-row items-center gap-3">
            <div
              className="px-4 py-1.5 rounded-xl border text-sm font-extrabold"
              style={{
                backgroundColor: isImpact ? "rgba(244, 63, 94, 0.24)" : "rgba(34, 211, 238, 0.16)",
                borderColor: isImpact ? "rgba(244, 63, 94, 0.65)" : "rgba(34, 211, 238, 0.4)",
                color: isImpact ? "#fda4af" : "#67e8f9",
              }}
            >
              {`${bpmText} BPM LOCKED`}
            </div>
            <div className="px-3.5 py-1.5 rounded-xl bg-white/10 border border-white/15 text-xs font-bold text-slate-200">
              {`BEAT ${String(beatNum).padStart(2, "0")}`}
            </div>
            <div className="px-3.5 py-1.5 rounded-xl bg-white/10 border border-white/15 text-xs font-bold text-emerald-300">
              {`${bands.lufs.toFixed(1)} LUFS`}
            </div>
          </div>
        </div>

        {/* MIDDLE 12-COL CSS GRID STAGE */}
        <div className="grid grid-cols-12 gap-5" style={{ height: 392 }}>
          {/* LEFT 7 COLS: BEAT-LOCKED PHYSICS ORB + SHOCKWAVE + SVG SPECTRUM CURVE */}
          <div className="col-span-7 flex flex-col justify-between p-5 rounded-3xl bg-slate-950/55 border border-white/15 backdrop-blur-lg shadow-2xl">
            <div className="flex flex-row items-center justify-between">
              <div className="flex flex-row items-center gap-2">
                <div
                  className="rounded-full"
                  style={{
                    width: 10,
                    height: 10,
                    backgroundColor: isImpact ? "#f43f5e" : "#22d3ee",
                  }}
                />
                <div className="text-xs font-bold tracking-wider text-slate-300">
                  KICK-SYNCED PHYSICS REACTOR
                </div>
              </div>
              <div
                className="px-3 py-1 rounded-full text-xs font-bold"
                style={{
                  backgroundColor: isImpact ? "rgba(244, 63, 94, 0.28)" : "rgba(148, 163, 184, 0.16)",
                  color: isImpact ? "#fecdd3" : "#cbd5e1",
                }}
              >
                {beat.isKick ? "KICK IMPACT 1.00" : `IMPULSE ${beat.impulse.toFixed(2)}`}
              </div>
            </div>

            {/* Center SVG Stage: Pulsing Orb + Shockwave Ring + Beat Phase Arc */}
            <div className="flex flex-row items-center justify-center" style={{ height: 205 }}>
              <svg width={620} height={205} viewBox="0 0 620 205">
                {/* Outer reference orbit */}
                <circle
                  cx={310}
                  cy={102}
                  r={92}
                  fill="none"
                  stroke="rgba(148, 163, 184, 0.22)"
                  strokeWidth={2}
                />
                {/* Beat phase sweep arc */}
                <path
                  d={buildArcPath(310, 102, 92, phaseSweep)}
                  fill="none"
                  stroke={hudAccent}
                  strokeWidth={5}
                />
                {/* Kick-synced expanding shockwave ring */}
                <circle
                  cx={310}
                  cy={102}
                  r={shockR}
                  fill="none"
                  stroke={orbColor}
                  strokeOpacity={shockOpacity}
                  strokeWidth={Math.max(2, Math.round(6 - shockProgress * 4))}
                />
                {/* Secondary shockwave ripple */}
                <circle
                  cx={310}
                  cy={102}
                  r={shock2R}
                  fill="none"
                  stroke="#38bdf8"
                  strokeOpacity={shock2Opacity}
                  strokeWidth={2}
                />
                {/* Secondary harmonic halo */}
                <circle
                  cx={310}
                  cy={102}
                  r={orbHaloR}
                  fill={orbColor}
                  fillOpacity={0.18 + beat.impulse * 0.2}
                />
                {/* Core beat-spring orb */}
                <circle
                  cx={310}
                  cy={102}
                  r={orbCoreR}
                  fill={orbColor}
                  fillOpacity={0.92}
                />
                {/* Inner specular hot core */}
                <circle
                  cx={310}
                  cy={102}
                  r={Math.max(14, Math.round(orbCoreR * 0.45))}
                  fill="#ffffff"
                  fillOpacity={0.65 + punch * 0.3}
                />
                {/* Symmetric telemetry ticks */}
                <line x1={82} y1={102} x2={182} y2={102} stroke="rgba(148,163,184,0.28)" strokeWidth={2} />
                <line x1={438} y1={102} x2={538} y2={102} stroke="rgba(148,163,184,0.28)" strokeWidth={2} />
                <circle cx={82} cy={102} r={4} fill="#22d3ee" />
                <circle cx={538} cy={102} r={4} fill="#f43f5e" />
              </svg>
            </div>

            {/* Live SVG Cubic-Bezier Spectrum Curve */}
            <div className="flex flex-col">
              <svg width={620} height={118} viewBox="0 0 620 118">
                <path d={areaD} fill="#8b5cf6" fillOpacity={0.28} />
                <path d={strokeD} fill="none" stroke="#38bdf8" strokeWidth={3} />
              </svg>
            </div>
          </div>

          {/* RIGHT 5 COLS: MULTI-BAND ENERGY METERS + 2x2 TELEMETRY BENTO */}
          <div className="col-span-5 flex flex-col gap-4">
            {/* Multi-band physical energy card */}
            <div className="flex flex-col gap-3 p-5 rounded-3xl bg-slate-950/55 border border-white/15 backdrop-blur-lg">
              <div className="flex flex-row items-center justify-between">
                <div className="text-xs font-bold tracking-wider text-slate-300">
                  4-BAND PHYSICAL ENERGY
                </div>
                <div className="text-xs font-bold text-cyan-300">
                  USEAUDIOBANDS()
                </div>
              </div>

              {bandRows.map((b) => {
                const pct = Math.round(b.val * 100);
                return (
                  <div key={b.name} className="flex flex-col gap-1">
                    <div className="flex flex-row items-center justify-between">
                      <div className="flex flex-row items-center gap-2">
                        <div className="text-xs font-extrabold text-white">{b.name}</div>
                        <div className="text-xs font-semibold text-slate-400">{b.range}</div>
                      </div>
                      <div className={`px-2 py-0.5 rounded-md text-xs font-bold ${b.pillCls}`}>
                        {`${pct}%`}
                      </div>
                    </div>
                    <div className="w-full rounded-full bg-white/10" style={{ height: 10 }}>
                      <div
                        className="rounded-full"
                        style={{
                          width: `${Math.max(4, pct)}%`,
                          height: 10,
                          backgroundColor: b.color,
                        }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>

            {/* 2x2 Telemetry Bento */}
            <div className="grid grid-cols-2 gap-3" style={{ height: 158 }}>
              <div className="flex flex-col justify-between p-4 rounded-2xl bg-slate-950/55 border border-cyan-400/25 backdrop-blur-md">
                <div className="text-xs font-bold text-cyan-300">TEMPO TRACKER</div>
                <div className="text-2xl font-extrabold text-white">{`${bpmText} BPM`}</div>
                <div className="text-xs font-semibold text-slate-400">
                  {`CONF ${Math.round((beat.bpmConfidence || 0) * 100)}% - PHASE ${beat.beatPhase.toFixed(2)}`}
                </div>
              </div>

              <div className="flex flex-col justify-between p-4 rounded-2xl bg-slate-950/55 border border-rose-400/25 backdrop-blur-md">
                <div className="text-xs font-bold text-rose-300">SPRING PHYSICS</div>
                <div className="text-2xl font-extrabold text-white">{`${punch.toFixed(2)}x`}</div>
                <div className="text-xs font-semibold text-slate-400">
                  {`BEAT +${Math.max(0, beat.framesSinceBeat)}F - KICK +${Math.max(0, beat.framesSinceKick)}F`}
                </div>
              </div>
            </div>
          </div>
        </div>

        {/* BOTTOM FULL-WIDTH 32-BAND FFT SPECTRUM EQUALIZER DOCK */}
        <div className="flex flex-col justify-between px-6 py-4 rounded-3xl bg-slate-950/60 border border-white/15 backdrop-blur-lg" style={{ height: 162 }}>
          <div className="flex flex-row items-center justify-between">
            <div className="text-xs font-bold tracking-wider text-slate-300">
              32-BAND REAL-TIME FFT SPECTRUM - VISUALIZEAUDIO()
            </div>
            <div className="text-xs font-bold text-slate-400">
              {`PEAK ${Math.round(bands.dominantFreqHz)} HZ - RMS ${(bands.rms * 100).toFixed(0)}% - FRAME ${frame}/${durationInFrames}`}
            </div>
          </div>

          <div
            className="flex flex-row items-end justify-between w-full"
            style={{ height: 102 }}
          >
            {bars32.map((val, idx) => {
              const barH = Math.max(8, Math.round(val * 96));
              const t = idx / 31;
              const barColor =
                t < 0.33
                  ? interpolateColors(t / 0.33, [0, 1], ["#f43f5e", "#a855f7"])
                  : t < 0.66
                    ? interpolateColors((t - 0.33) / 0.33, [0, 1], ["#a855f7", "#22d3ee"])
                    : interpolateColors((t - 0.66) / 0.34, [0, 1], ["#22d3ee", "#34d399"]);
              return (
                <div
                  key={idx}
                  className="rounded-t-md"
                  style={{
                    width: 28,
                    height: barH,
                    backgroundColor: barColor,
                    opacity: 0.78 + val * 0.22,
                  }}
                />
              );
            })}
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="BeatLockedShowcase"
    component={BeatLockedShowcase}
    durationInFrames={90}
    fps={30}
    width={1280}
    height={720}
  />
);

registerRoot(Root);
