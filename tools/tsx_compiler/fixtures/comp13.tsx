// comp13.tsx — WaveBars
import React from "react";
import {
  AbsoluteFill,
  Composition,
  useCurrentFrame,
} from "remotion";

const COLORS = ["#22d3ee", "#818cf8", "#c084fc"];
const BAR_COUNT = 20;

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const bars = new Array(BAR_COUNT).fill(0).map((_, i) => {
    const wave = Math.sin(frame * 0.2 + i * 0.55);
    const wave2 = Math.cos(frame * 0.11 + i * 0.3);
    const height = Math.round(34 + (wave * 0.5 + 0.5) * 120 + wave2 * 28);
    return {
      height: Math.max(18, Math.min(220, height)),
      color: COLORS[i % COLORS.length],
    };
  });

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#07111f",
        justifyContent: "center",
        alignItems: "center",
        padding: 40,
        gap: 22,
      }}
    >
      <div
        style={{
          display: "flex",
          flexDirection: "row",
          alignItems: "flex-end",
          justifyContent: "space-between",
          width: 560,
          height: 224,
          paddingLeft: 12,
          paddingRight: 12,
          paddingBottom: 10,
          borderRadius: 18,
          backgroundColor: "#0d1b2e",
        }}
      >
        {bars.map((bar, i) => (
          <div
            key={i}
            style={{
              width: 18,
              height: bar.height,
              borderRadius: 9,
              backgroundColor: bar.color,
            }}
          />
        ))}
      </div>
      <div style={{ color: "#64748b", fontSize: 16, fontWeight: 700 }}>
        {`WAVE BARS · FRAME ${frame}`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="WaveBars"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
