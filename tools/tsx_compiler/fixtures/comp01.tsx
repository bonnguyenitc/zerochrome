// comp01.tsx — HelloSpring
// Genuine Remotion v4 TSX: imports only from "react" and "remotion".
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const s = spring({ frame, fps, config: { damping: 12, stiffness: 120 } });
  const ty = interpolate(s, [0, 1], [70, 0]);
  const scale = 0.65 + s * 0.35;
  const subOpacity = interpolate(frame, [20, 46], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const subY = interpolate(frame, [20, 46], [18, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0b1020",
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      <div
        style={{
          width: 430,
          height: 128,
          borderRadius: 28,
          backgroundColor: "#1d4ed8",
          display: "flex",
          justifyContent: "center",
          alignItems: "center",
          transform: `translateY(${ty}px) scale(${scale})`,
        }}
      >
        <div style={{ color: "#ffffff", fontSize: 46, fontWeight: 800 }}>
          RATTLE TSX
        </div>
      </div>
      <div
        style={{
          marginTop: 30,
          color: "#93c5fd",
          fontSize: 20,
          fontWeight: 700,
          opacity: subOpacity,
          transform: `translateY(${subY}px)`,
        }}
      >
        ZERO CHROMIUM · NATIVE ENGINE
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="HelloSpring"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
