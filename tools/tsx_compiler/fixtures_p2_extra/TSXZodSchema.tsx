// TSXZodSchema — real zod@3 schema + @remotion/zod-types zColor()
import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import { z } from "zod";
import { zColor } from "@remotion/zod-types";

export const schema = z.object({
  title: z.string().min(1),
  accent: zColor().default("#22c55e"),
  count: z.number().int().min(1).max(50).default(5),
});

type Props = z.infer<typeof schema>;

const Main: React.FC<Props> = ({ title, accent, count }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const s = spring({ frame, fps, config: { damping: 12, stiffness: 140 } });
  const scale = interpolate(s, [0, 1], [0.7, 1]);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0b1020",
        justifyContent: "center",
        alignItems: "center",
        gap: 18,
      }}
    >
      <div style={{ color: "#64748b", fontSize: 18, fontWeight: 700 }}>
        ZOD SCHEMA VALIDATED
      </div>
      <div
        style={{
          paddingLeft: 40,
          paddingRight: 40,
          paddingTop: 20,
          paddingBottom: 20,
          borderRadius: 24,
          backgroundColor: accent,
          transform: `scale(${scale})`,
        }}
      >
        <div style={{ color: "#ffffff", fontSize: 44, fontWeight: 800 }}>
          {title}
        </div>
      </div>
      <div
        style={{
          display: "flex",
          flexDirection: "row",
          gap: 8,
          justifyContent: "center",
          alignItems: "center",
        }}
      >
        {new Array(count).fill(0).map((_, i) => (
          <div
            key={i}
            style={{
              width: 14,
              height: 14,
              borderRadius: "50%",
              backgroundColor: "#ffffff",
            }}
          />
        ))}
      </div>
      <div style={{ color: "#94a3b8", fontSize: 18 }}>{`COUNT ${count}`}</div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="TSXZodSchema"
    component={Main}
    schema={schema}
    defaultProps={{ title: "ZOD OK", accent: "#38bdf8", count: 5 }}
    durationInFrames={60}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
