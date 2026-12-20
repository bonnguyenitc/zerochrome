// comp19.tsx — InputPropsBadge (getInputProps / defaultProps / --props override)
import React from "react";
import {
  AbsoluteFill,
  Composition,
  getInputProps,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

type BadgeProps = {
  title: string;
  accent: string;
};

const DEFAULTS: BadgeProps = {
  title: "DEFAULT BADGE",
  accent: "#3b82f6",
};

const Main: React.FC<BadgeProps> = ({ title, accent }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const input = getInputProps() as Partial<BadgeProps>;
  const resolvedTitle = input.title || title || DEFAULTS.title;
  const resolvedAccent = input.accent || accent || DEFAULTS.accent;
  const s = spring({ frame, fps, config: { damping: 12, stiffness: 140 } });
  const scale = interpolate(s, [0, 1], [0.7, 1]);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0b1020",
        justifyContent: "center",
        alignItems: "center",
        gap: 22,
      }}
    >
      <div style={{ color: "#64748b", fontSize: 18, fontWeight: 700 }}>
        INPUT PROPS BADGE
      </div>
      <div
        style={{
          paddingLeft: 44,
          paddingRight: 44,
          paddingTop: 22,
          paddingBottom: 22,
          borderRadius: 26,
          backgroundColor: resolvedAccent,
          transform: `scale(${scale})`,
        }}
      >
        <div style={{ color: "#ffffff", fontSize: 44, fontWeight: 800 }}>
          {resolvedTitle}
        </div>
      </div>
      <div style={{ color: "#94a3b8", fontSize: 18 }}>
        {`accent ${resolvedAccent}`}
      </div>
    </AbsoluteFill>
  );
};

Main.defaultProps = DEFAULTS;

export const Root: React.FC = () => (
  <Composition
    id="InputPropsBadge"
    component={Main}
    durationInFrames={60}
    fps={30}
    width={640}
    height={360}
    defaultProps={DEFAULTS}
  />
);

export default Main;
