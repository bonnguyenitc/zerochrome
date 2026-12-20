// comp02.tsx — CountUp
import React from "react";
import {
  AbsoluteFill,
  Composition,
  Easing,
  interpolate,
  useCurrentFrame,
} from "remotion";

const Main: React.FC = () => {
  const frame = useCurrentFrame();

  const progress = interpolate(frame, [0, 90], [0, 1], {
    easing: Easing.out(Easing.cubic),
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const value = Math.floor(progress * 1000);
  const barPct = Math.max(4, progress * 100);
  const pulse = interpolate(frame, [0, 12], [0.4, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0f172a",
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      <div
        style={{
          color: "#38bdf8",
          fontSize: 18,
          fontWeight: 700,
          opacity: pulse,
          marginBottom: 14,
        }}
      >
        ACTIVE USERS
      </div>
      <div style={{ color: "#f8fafc", fontSize: 92, fontWeight: 800 }}>
        {value.toLocaleString("en-US")}
      </div>
      <div
        style={{
          marginTop: 26,
          width: 480,
          height: 22,
          backgroundColor: "#1e293b",
          borderRadius: 11,
          display: "flex",
          flexDirection: "row",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            width: `${barPct}%`,
            height: 22,
            backgroundColor: "#22c55e",
            borderRadius: 11,
          }}
        />
      </div>
      <div style={{ marginTop: 16, color: "#94a3b8", fontSize: 16 }}>
        {`${Math.round(progress * 100)}% of quarterly target`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="CountUp"
    component={Main}
    durationInFrames={120}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
