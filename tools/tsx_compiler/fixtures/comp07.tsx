// comp07.tsx — StaggeredList
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

const ITEMS = [
  { label: "TRANSPILE TSX", color: "#38bdf8" },
  { label: "RUN REACT HOOKS", color: "#a78bfa" },
  { label: "YOGA FLEXBOX", color: "#34d399" },
  { label: "RASTER TO FRAMES", color: "#fbbf24" },
];

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0b1020",
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 14, width: 460 }}>
        {ITEMS.map((item, i) => {
          const delay = i * 9;
          const s = spring({
            frame: Math.max(0, frame - delay),
            fps,
            config: { damping: 14, stiffness: 110 },
          });
          const x = interpolate(s, [0, 1], [-140, 0]);
          const opacity = interpolate(s, [0, 0.6], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
          });
          return (
            <div
              key={item.label}
              style={{
                display: "flex",
                flexDirection: "row",
                alignItems: "center",
                height: 54,
                borderRadius: 14,
                backgroundColor: "#141f38",
                paddingLeft: 18,
                paddingRight: 18,
                gap: 16,
                transform: `translateX(${x}px)`,
                opacity,
              }}
            >
              <div
                style={{
                  width: 18,
                  height: 18,
                  borderRadius: "50%",
                  backgroundColor: item.color,
                }}
              />
              <div style={{ color: "#e2e8f0", fontSize: 22, fontWeight: 700 }}>
                {item.label}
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
    id="StaggeredList"
    component={Main}
    durationInFrames={120}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
