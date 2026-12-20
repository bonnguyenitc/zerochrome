// comp11.tsx — AnimatedCircle
import React from "react";
import {
  AbsoluteFill,
  Composition,
  Easing,
  interpolate,
  useCurrentFrame,
} from "remotion";

const ease = Easing.bezier(0.25, 0.1, 0.25, 1);

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const cycle = (frame % 45) / 45;
  const p = ease(cycle);
  const size = interpolate(p, [0, 1], [110, 300]);
  const inner = interpolate(p, [0, 1], [58, 120]);
  const ringOpacity = interpolate(p, [0, 1], [0.85, 0.35]);
  const x = Math.round(240 - size / 2);
  const y = Math.round(240 - size / 2);
  const ix = Math.round(240 - inner / 2);
  const iy = Math.round(240 - inner / 2);

  return (
    <AbsoluteFill style={{ backgroundColor: "#0f172a" }}>
      <div
        style={{
          position: "absolute",
          left: x,
          top: y,
          width: size,
          height: size,
          borderRadius: "50%",
          backgroundColor: "#0ea5e9",
          opacity: ringOpacity,
        }}
      />
      <div
        style={{
          position: "absolute",
          left: ix,
          top: iy,
          width: inner,
          height: inner,
          borderRadius: "50%",
          backgroundColor: "#f0f9ff",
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
        {`BEZIER(0.25, 0.1, 0.25, 1) · ${Math.round(size)}px`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="AnimatedCircle"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={480}
    height={480}
  />
);

export default Main;
