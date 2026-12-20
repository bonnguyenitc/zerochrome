// comp05.tsx — LoopingOrbit
import React from "react";
import {
  AbsoluteFill,
  Composition,
  Loop,
  useCurrentFrame,
} from "remotion";

const Orbit: React.FC = () => {
  const frame = useCurrentFrame();
  const angle = (frame / 30) * Math.PI * 2;
  const radius = 112;
  const x = 320 + Math.cos(angle) * radius - 22;
  const y = 180 + Math.sin(angle) * radius - 22;
  const trailAngle = angle - 0.5;
  const tx = 320 + Math.cos(trailAngle) * radius - 15;
  const ty = 180 + Math.sin(trailAngle) * radius - 15;

  return (
    <AbsoluteFill style={{ backgroundColor: "#07111f" }}>
      <div
        style={{
          position: "absolute",
          left: 320 - 46,
          top: 180 - 46,
          width: 92,
          height: 92,
          borderRadius: "50%",
          backgroundColor: "#facc15",
        }}
      />
      <div
        style={{
          position: "absolute",
          left: 320 - 150,
          top: 180 - 150,
          width: 300,
          height: 300,
          borderRadius: "50%",
          border: "2px solid #1e3a8a",
        }}
      />
      <div
        style={{
          position: "absolute",
          left: Math.round(tx),
          top: Math.round(ty),
          width: 30,
          height: 30,
          borderRadius: "50%",
          backgroundColor: "#38bdf8",
          opacity: 0.45,
        }}
      />
      <div
        style={{
          position: "absolute",
          left: Math.round(x),
          top: Math.round(y),
          width: 44,
          height: 44,
          borderRadius: "50%",
          backgroundColor: "#22d3ee",
        }}
      />
      <div
        style={{
          position: "absolute",
          left: 40,
          top: 24,
          color: "#94a3b8",
          fontSize: 16,
          fontWeight: 700,
        }}
      >
        {`LOOP FRAME ${frame}`}
      </div>
    </AbsoluteFill>
  );
};

const Main: React.FC = () => {
  return (
    <AbsoluteFill style={{ backgroundColor: "#07111f" }}>
      <Loop durationInFrames={30} times={3} name="OrbitLoop">
        <Orbit />
      </Loop>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="LoopingOrbit"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
