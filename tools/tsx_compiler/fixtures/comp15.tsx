// comp15.tsx — FadeTransition (1920x1080 crossfade of two AbsoluteFill layers)
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolate,
  useCurrentFrame,
} from "remotion";

const clamp = {
  extrapolateLeft: "clamp" as const,
  extrapolateRight: "clamp" as const,
};

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const aOpacity = interpolate(frame, [25, 50], [1, 0], clamp);
  const bOpacity = interpolate(frame, [25, 50], [0, 1], clamp);
  const zoom = interpolate(frame, [0, 75], [1, 1.08], clamp);

  return (
    <AbsoluteFill style={{ backgroundColor: "#000000" }}>
      <AbsoluteFill
        style={{
          backgroundColor: "#1d4ed8",
          opacity: aOpacity,
          justifyContent: "center",
          alignItems: "center",
        }}
      >
        <div style={{ color: "#ffffff", fontSize: 140, fontWeight: 800 }}>
          BEFORE
        </div>
      </AbsoluteFill>
      <AbsoluteFill
        style={{
          backgroundColor: "#ea580c",
          opacity: bOpacity,
          justifyContent: "center",
          alignItems: "center",
          transform: `scale(${zoom})`,
        }}
      >
        <div style={{ color: "#ffffff", fontSize: 140, fontWeight: 800 }}>
          AFTER
        </div>
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="FadeTransition"
    component={Main}
    durationInFrames={75}
    fps={30}
    width={1920}
    height={1080}
  />
);

export default Main;
