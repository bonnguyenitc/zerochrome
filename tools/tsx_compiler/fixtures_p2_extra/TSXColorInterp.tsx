// TSXColorInterp — interpolateColors() driving a full-screen background
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolateColors,
  useCurrentFrame,
} from "remotion";

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const background = interpolateColors(frame, [0, 40], [
    "#ff0000",
    "#0000ff",
  ]);
  return (
    <AbsoluteFill
      style={{
        backgroundColor: background,
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      <div style={{ color: "#ffffff", fontSize: 56, fontWeight: 800 }}>
        {`RGB ${frame}`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="TSXColorInterp"
    component={Main}
    durationInFrames={60}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
