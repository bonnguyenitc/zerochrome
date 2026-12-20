// comp04.tsx — SeriesSequence
import React from "react";
import {
  AbsoluteFill,
  Composition,
  Series,
  interpolate,
  useCurrentFrame,
} from "remotion";

const SceneA: React.FC = () => {
  const frame = useCurrentFrame();
  const opacity = interpolate(frame, [0, 18], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#1e3a8a",
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      <div style={{ opacity, textAlign: "center" }}>
        <div style={{ color: "#bfdbfe", fontSize: 20, fontWeight: 700 }}>
          SERIES SCENE A
        </div>
        <div style={{ color: "#ffffff", fontSize: 64, fontWeight: 800, marginTop: 10 }}>
          ONE
        </div>
      </div>
    </AbsoluteFill>
  );
};

const SceneB: React.FC = () => {
  const frame = useCurrentFrame();
  const x = interpolate(frame, [0, 20], [-80, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const opacity = interpolate(frame, [0, 14], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#4c1d95",
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      <div style={{ transform: `translateX(${x}px)`, opacity, textAlign: "center" }}>
        <div style={{ color: "#ddd6fe", fontSize: 20, fontWeight: 700 }}>
          SERIES SCENE B
        </div>
        <div style={{ color: "#ffffff", fontSize: 64, fontWeight: 800, marginTop: 10 }}>
          TWO
        </div>
      </div>
    </AbsoluteFill>
  );
};

const Main: React.FC = () => {
  return (
    <AbsoluteFill style={{ backgroundColor: "#020617" }}>
      <Series>
        <Series.Sequence durationInFrames={55} name="SceneA">
          <SceneA />
        </Series.Sequence>
        <Series.Sequence durationInFrames={65} name="SceneB">
          <SceneB />
        </Series.Sequence>
      </Series>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="SeriesSequence"
    component={Main}
    durationInFrames={120}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
