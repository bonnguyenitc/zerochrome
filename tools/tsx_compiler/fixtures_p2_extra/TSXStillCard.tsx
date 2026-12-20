// TSXStillCard — <Still> registration (single-frame composition)
import React from "react";
import {
  AbsoluteFill,
  Still,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

const Poster: React.FC = () => {
  const frame = useCurrentFrame();
  const { width, height, fps } = useVideoConfig();
  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#1e1b4b",
        justifyContent: "center",
        alignItems: "center",
        gap: 16,
      }}
    >
      <div
        style={{
          width: 80,
          height: 8,
          borderRadius: 4,
          backgroundColor: "#f472b6",
        }}
      />
      <div style={{ color: "#f8fafc", fontSize: 64, fontWeight: 800 }}>
        STILL CARD
      </div>
      <div style={{ color: "#c4b5fd", fontSize: 24 }}>{`FRAME ${frame}`}</div>
      <div style={{ color: "#a5b4fc", fontSize: 16 }}>
        {`${width}×${height} @${fps}FPS`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Still
    id="TSXStillCard"
    component={Poster}
    width={640}
    height={360}
    fps={30}
    defaultProps={{}}
  />
);

export default Poster;
