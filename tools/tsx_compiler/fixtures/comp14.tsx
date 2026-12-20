// comp14.tsx — BezierPath (pure div dots along a cubic bezier, no SVG needed)
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolate,
  interpolateColors,
  useCurrentFrame,
} from "remotion";

const P0 = { x: 90, y: 290 };
const P1 = { x: 220, y: 10 };
const P2 = { x: 420, y: 340 };
const P3 = { x: 560, y: 70 };

const cubic = (t: number) => {
  const u = 1 - t;
  const x =
    u * u * u * P0.x +
    3 * u * u * t * P1.x +
    3 * u * t * t * P2.x +
    t * t * t * P3.x;
  const y =
    u * u * u * P0.y +
    3 * u * u * t * P1.y +
    3 * u * t * t * P2.y +
    t * t * t * P3.y;
  return { x, y };
};

const DOTS = 38;

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const progress = interpolate(frame, [0, 75], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const head = cubic(progress);

  return (
    <AbsoluteFill style={{ backgroundColor: "#0b1020" }}>
      {new Array(DOTS + 1).fill(0).map((_, i) => {
        const t = i / DOTS;
        const pt = cubic(t);
        const size = 12;
        const color = interpolateColors(t, [0, 1], ["#38bdf8", "#f472b6"]);
        return (
          <div
            key={i}
            style={{
              position: "absolute",
              left: Math.round(pt.x - size / 2),
              top: Math.round(pt.y - size / 2),
              width: size,
              height: size,
              borderRadius: "50%",
              backgroundColor: color,
            }}
          />
        );
      })}
      <div
        style={{
          position: "absolute",
          left: Math.round(head.x - 17),
          top: Math.round(head.y - 17),
          width: 34,
          height: 34,
          borderRadius: "50%",
          backgroundColor: "#fde047",
        }}
      />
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
        {`CUBIC BEZIER · t=${progress.toFixed(2)}`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="BezierPath"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
