// comp10.tsx — ImageReveal (Img + staticFile, PNG auto-converted to QOI)
import React from "react";
import {
  AbsoluteFill,
  Composition,
  Img,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const reveal = interpolate(frame, [0, 30], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const s = spring({ frame, fps, config: { damping: 11, stiffness: 95 } });
  const imgScale = interpolate(s, [0, 1], [0.6, 1]);
  const rotation = interpolate(frame, [0, 60], [-12, 6], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const badgeOpacity = interpolate(frame, [24, 46], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0b1020",
        flexDirection: "row",
        justifyContent: "center",
        alignItems: "center",
        gap: 28,
      }}
    >
      <div
        style={{
          width: 260,
          height: 260,
          opacity: reveal,
          transform: `scale(${imgScale}) rotate(${rotation}deg)`,
        }}
      >
        <Img
          src={staticFile("demo.png")}
          style={{ width: 260, height: 260, borderRadius: 28 }}
        />
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <div style={{ color: "#f8fafc", fontSize: 34, fontWeight: 800 }}>
          IMAGE REVEAL
        </div>
        <div style={{ color: "#94a3b8", fontSize: 16 }}>
          staticFile("demo.png") → QOI
        </div>
        <div
          style={{
            opacity: badgeOpacity,
            width: 140,
            height: 40,
            borderRadius: 20,
            backgroundColor: "#22c55e",
            display: "flex",
            justifyContent: "center",
            alignItems: "center",
            gap: 8,
          }}
        >
          <Img
            src={staticFile("demo.qoi")}
            style={{ width: 24, height: 24, borderRadius: "50%" }}
          />
          <div style={{ color: "#052e16", fontSize: 16, fontWeight: 700 }}>
            READY
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="ImageReveal"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
