// comp12.tsx — TextKaraoke (portrait 1080x1920, root gradient background)
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolateColors,
  useCurrentFrame,
} from "remotion";

const WORDS = [
  "WRITE",
  "YOUR",
  "SCENE",
  "IN",
  "REAL",
  "REMOTION",
  "TSX",
  "AND",
  "RENDER",
  "WITHOUT",
  "ANY",
  "BROWSER",
];

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  return (
    <AbsoluteFill
      style={{
        background: "linear-gradient(to bottom, #0b1020, #1e1b4b)",
        justifyContent: "center",
        alignItems: "center",
        padding: 80,
        gap: 48,
      }}
    >
      <div style={{ color: "#a5b4fc", fontSize: 44, fontWeight: 800 }}>
        TEXT KARAOKE
      </div>
      <div
        style={{
          display: "flex",
          flexDirection: "row",
          flexWrap: "wrap",
          justifyContent: "center",
          gap: 34,
          width: 940,
        }}
      >
        {WORDS.map((word, i) => {
          const start = 8 + i * 8;
          const color = interpolateColors(
            frame,
            [start, start + 10],
            ["#475569", "#fde047"],
          );
          return (
            <div
              key={`${word}-${i}`}
              style={{
                color,
                fontSize: 88,
                fontWeight: 800,
              }}
            >
              {word}
            </div>
          );
        })}
      </div>
      <div style={{ color: "#64748b", fontSize: 34 }}>
        {`FRAME ${frame} · 1080×1920 PORTRAIT`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="TextKaraoke"
    component={Main}
    durationInFrames={120}
    fps={30}
    width={1080}
    height={1920}
  />
);

export default Main;
