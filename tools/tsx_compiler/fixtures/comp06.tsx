// comp06.tsx — FreezeFrame
import React from "react";
import {
  AbsoluteFill,
  Composition,
  Freeze,
  interpolate,
  useCurrentFrame,
} from "remotion";

const AnimatedBars: React.FC = () => {
  const frame = useCurrentFrame();
  const grow = interpolate(frame, [0, 30], [10, 180], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const x = interpolate(frame, [0, 30], [80, 420], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center" }}>
      <div
        style={{
          width: 480,
          height: 200,
          borderRadius: 20,
          backgroundColor: "#111c33",
          position: "relative",
        }}
      >
        <div
          style={{
            position: "absolute",
            left: 30,
            bottom: 30,
            width: 70,
            height: Math.round(grow),
            backgroundColor: "#38bdf8",
            borderRadius: 10,
          }}
        />
        <div
          style={{
            position: "absolute",
            left: Math.round(x),
            top: 40,
            width: 64,
            height: 64,
            borderRadius: "50%",
            backgroundColor: "#f472b6",
          }}
        />
      </div>
    </AbsoluteFill>
  );
};

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  return (
    <AbsoluteFill style={{ backgroundColor: "#0b1020" }}>
      <Freeze frame={15} active>
        <AnimatedBars />
      </Freeze>
      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          bottom: 10,
          textAlign: "center",
          color: "#64748b",
          fontSize: 14,
          fontWeight: 700,
        }}
      >
        {`OUTSIDE FREEZE · frame ${frame}`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="FreezeFrame"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
