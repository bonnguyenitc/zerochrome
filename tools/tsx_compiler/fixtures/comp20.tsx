// comp20.tsx — ThreeDOrbitFallback
// A 3D wireframe cube projected in plain JS with Math.sin/Math.cos, drawn as
// chains of small rounded divs (no WebGL, no SVG, no external libraries).
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolateColors,
  useCurrentFrame,
} from "remotion";

type Vec3 = [number, number, number];

const VERTS: Vec3[] = [
  [-1, -1, -1],
  [1, -1, -1],
  [1, 1, -1],
  [-1, 1, -1],
  [-1, -1, 1],
  [1, -1, 1],
  [1, 1, 1],
  [-1, 1, 1],
];

const EDGES: Array<[number, number]> = [
  [0, 1],
  [1, 2],
  [2, 3],
  [3, 0],
  [4, 5],
  [5, 6],
  [6, 7],
  [7, 4],
  [0, 4],
  [1, 5],
  [2, 6],
  [3, 7],
];

const rotate = (p: Vec3, ay: number, ax: number): Vec3 => {
  const [x, y, z] = p;
  const cy = Math.cos(ay);
  const sy = Math.sin(ay);
  const x1 = x * cy - z * sy;
  const z1 = x * sy + z * cy;
  const cx = Math.cos(ax);
  const sx = Math.sin(ax);
  const y2 = y * cx - z1 * sx;
  const z2 = y * sx + z1 * cx;
  return [x1, y2, z2];
};

const project = (p: Vec3): { x: number; y: number; depth: number } => {
  const dist = 4.2;
  const f = dist / (dist - p[2]);
  return {
    x: 320 + p[0] * 74 * f,
    y: 180 + p[1] * 74 * f,
    depth: (p[2] + 1.74) / 3.48,
  };
};

const SAMPLES_PER_EDGE = 13;

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const ay = frame * 0.045 + 0.5;
  const ax = frame * 0.021 + 0.35;
  const rotated = VERTS.map((v) => rotate(v, ay, ax));
  const projected = rotated.map(project);
  const dots: Array<{ x: number; y: number; size: number; color: string }> = [];

  for (const [a, b] of EDGES) {
    const pa = rotated[a];
    const pb = rotated[b];
    const edgeColor = interpolateColors(
      (pa[2] + pb[2] + 2) / 4,
      [0, 1],
      ["#334155", "#38bdf8"],
    );
    for (let s = 0; s < SAMPLES_PER_EDGE; s++) {
      const t = s / (SAMPLES_PER_EDGE - 1);
      const p: Vec3 = [
        pa[0] + (pb[0] - pa[0]) * t,
        pa[1] + (pb[1] - pa[1]) * t,
        pa[2] + (pb[2] - pa[2]) * t,
      ];
      const q = project(p);
      dots.push({
        x: Math.round(q.x - 2.5),
        y: Math.round(q.y - 2.5),
        size: 5,
        color: edgeColor,
      });
    }
  }
  for (let i = 0; i < projected.length; i++) {
    const q = projected[i];
    const size = 10 + Math.round(q.depth * 8);
    dots.push({
      x: Math.round(q.x - size / 2),
      y: Math.round(q.y - size / 2),
      size,
      color: q.depth > 0.55 ? "#fde047" : "#a78bfa",
    });
  }

  return (
    <AbsoluteFill style={{ backgroundColor: "#050a16" }}>
      {dots.map((d, i) => (
        <div
          key={i}
          style={{
            position: "absolute",
            left: d.x,
            top: d.y,
            width: d.size,
            height: d.size,
            borderRadius: "50%",
            backgroundColor: d.color,
          }}
        />
      ))}
      <div
        style={{
          position: "absolute",
          left: 24,
          top: 20,
          color: "#64748b",
          fontSize: 16,
          fontWeight: 700,
        }}
      >
        {`3D WIREFRAME CUBE · JS PROJECTION · ${dots.length} DOTS`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="ThreeDOrbitFallback"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
