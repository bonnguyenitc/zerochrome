// comp08.tsx — GridCards
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

const CARDS = [
  { title: "COMPILER", accent: "#38bdf8" },
  { title: "LAYOUT", accent: "#34d399" },
  { title: "MEDIA", accent: "#a78bfa" },
  { title: "AUDIO", accent: "#fbbf24" },
  { title: "MOTION", accent: "#fb7185" },
  { title: "OUTPUT", accent: "#22d3ee" },
];

const Main: React.FC<{ title?: string }> = ({ title = "PIPELINE CARDS" }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const headerOpacity = interpolate(frame, [0, 14], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill style={{ backgroundColor: "#0f172a", padding: 36 }}>
      <div
        style={{
          color: "#f8fafc",
          fontSize: 28,
          fontWeight: 800,
          opacity: headerOpacity,
          marginBottom: 18,
        }}
      >
        {title}
      </div>
      <div
        style={{
          display: "flex",
          flexDirection: "row",
          flexWrap: "wrap",
          gap: 18,
          width: 728,
        }}
      >
        {CARDS.map((card, i) => {
          const s = spring({
            frame: Math.max(0, frame - i * 5),
            fps,
            config: { damping: 13, stiffness: 130 },
          });
          const scale = interpolate(s, [0, 1], [0.86, 1]);
          return (
            <div
              key={card.title}
              style={{
                width: 224,
                height: 142,
                borderRadius: 18,
                backgroundColor: "#1e293b",
                border: `2px solid ${card.accent}`,
                padding: 16,
                display: "flex",
                flexDirection: "column",
                justifyContent: "space-between",
                transform: `scale(${scale})`,
              }}
            >
              <div
                style={{
                  width: 36,
                  height: 6,
                  borderRadius: 3,
                  backgroundColor: card.accent,
                }}
              />
              <div style={{ color: "#e2e8f0", fontSize: 24, fontWeight: 700 }}>
                {card.title}
              </div>
              <div style={{ color: "#64748b", fontSize: 14 }}>
                {`CARD 0${i + 1}`}
              </div>
            </div>
          );
        })}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="GridCards"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={800}
    height={450}
    defaultProps={{ title: "PIPELINE CARDS" }}
  />
);

export default Main;
