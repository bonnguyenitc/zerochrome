// comp16.tsx — DataChart (defaultProps data array -> spring-animated bar chart)
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

type ChartProps = {
  data: number[];
  title: string;
  accent: string;
};

const CHART_HEIGHT = 240;

const Main: React.FC<ChartProps> = ({
  data = [42, 68, 35, 90, 55, 73],
  title = "QUARTERLY MOMENTUM",
  accent = "#38bdf8",
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const maxValue = Math.max(...data, 1);
  const barWidth = Math.round(560 / data.length) - 22;

  return (
    <AbsoluteFill style={{ backgroundColor: "#0f172a", padding: 44 }}>
      <div style={{ color: "#f8fafc", fontSize: 32, fontWeight: 800 }}>
        {title}
      </div>
      <div style={{ color: "#64748b", fontSize: 15, marginTop: 4, marginBottom: 22 }}>
        SPRING-ANIMATED BAR CHART
      </div>
      <div
        style={{
          display: "flex",
          flexDirection: "row",
          alignItems: "flex-end",
          justifyContent: "space-between",
          width: 712,
          height: CHART_HEIGHT,
          borderBottom: `2px solid #334155`,
          paddingLeft: 12,
          paddingRight: 12,
        }}
      >
        {data.map((value, i) => {
          const s = spring({
            frame: Math.max(0, frame - 6 - i * 5),
            fps,
            config: { damping: 12, stiffness: 120 },
          });
          const height = interpolate(
            s,
            [0, 1],
            [6, Math.round((value / maxValue) * (CHART_HEIGHT - 22))],
          );
          const color = i % 2 === 0 ? accent : "#a78bfa";
          return (
            <div
              key={i}
              style={{
                width: barWidth,
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                gap: 8,
              }}
            >
              <div style={{ color: "#e2e8f0", fontSize: 17, fontWeight: 700 }}>
                {Math.round(value * s)}
              </div>
              <div
                style={{
                  width: barWidth,
                  height: Math.max(4, Math.round(height)),
                  borderRadius: 10,
                  backgroundColor: color,
                }}
              />
            </div>
          );
        })}
      </div>
      <div
        style={{
          display: "flex",
          flexDirection: "row",
          justifyContent: "space-between",
          width: 712,
          marginTop: 12,
          paddingLeft: 12,
          paddingRight: 12,
        }}
      >
        {data.map((_, i) => (
          <div
            key={i}
            style={{
              width: barWidth,
              color: "#94a3b8",
              fontSize: 16,
              fontWeight: 700,
              textAlign: "center",
            }}
          >
            {`Q${i + 1}`}
          </div>
        ))}
      </div>
    </AbsoluteFill>
  );
};

const defaultData = [42, 68, 35, 90, 55, 73];

export const Root: React.FC = () => (
  <Composition
    id="DataChart"
    component={Main}
    durationInFrames={100}
    fps={30}
    width={800}
    height={450}
    defaultProps={{
      data: defaultData,
      title: "QUARTERLY MOMENTUM",
      accent: "#38bdf8",
    }}
  />
);

export default Main;
