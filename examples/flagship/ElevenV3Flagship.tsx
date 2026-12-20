// ElevenV3Flagship.tsx — Real Remotion v4 TSX composition rendered natively via
// Tier A zero-Chromium @remotion-rattle/renderer -> native Rattle ELF.
import React from "react";
import {
  AbsoluteFill,
  Composition,
  Sequence,
  interpolate,
  registerRoot,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

type FlagshipProps = {
  headline: string;
  subline: string;
  accentColor: string;
  badgeText: string;
};

const HeroReveal: React.FC<FlagshipProps> = ({
  headline,
  subline,
  accentColor,
  badgeText,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const pop = spring({
    frame,
    fps,
    config: { damping: 14, stiffness: 130, mass: 0.9 },
  });
  const slideY = interpolate(pop, [0, 1], [48, 0]);
  const opacity = interpolate(frame, [0, 14], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const orbRadius = interpolate(pop, [0, 1], [24, 96]);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#090714",
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      <div
        style={{
          position: "absolute",
          width: orbRadius * 2,
          height: orbRadius * 2,
          borderRadius: 999,
          backgroundColor: accentColor,
          opacity: 0.22,
          top: 64,
        }}
      />
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          transform: `translateY(${slideY}px)`,
          opacity,
        }}
      >
        <div
          style={{
            paddingLeft: 18,
            paddingRight: 18,
            paddingTop: 6,
            paddingBottom: 6,
            borderRadius: 999,
            backgroundColor: accentColor,
            color: "#090714",
            fontSize: 16,
            fontWeight: 700,
            marginBottom: 18,
          }}
        >
          {badgeText}
        </div>
        <div
          style={{
            color: "#f8fafc",
            fontSize: 56,
            fontWeight: 800,
          }}
        >
          {headline}
        </div>
        <div
          style={{
            color: "#a78bfa",
            fontSize: 24,
            fontWeight: 600,
            marginTop: 12,
          }}
        >
          {subline}
        </div>
      </div>
    </AbsoluteFill>
  );
};

const SpecStrip: React.FC<{ accentColor: string }> = ({ accentColor }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const barW = interpolate(
    spring({ frame, fps, config: { damping: 18, stiffness: 120 } }),
    [0, 1],
    [40, 520]
  );

  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-end",
        alignItems: "center",
        paddingBottom: 42,
      }}
    >
      <div
        style={{
          width: barW,
          height: 8,
          borderRadius: 999,
          backgroundColor: accentColor,
        }}
      />
      <div
        style={{
          color: "#94a3b8",
          fontSize: 15,
          fontWeight: 600,
          marginTop: 12,
        }}
      >
        {`ZERO CHROMIUM · TIER A TSX · FRAME ${frame}`}
      </div>
    </AbsoluteFill>
  );
};

const ElevenV3FlagshipScene: React.FC<FlagshipProps> = (props) => {
  return (
    <AbsoluteFill style={{ backgroundColor: "#090714" }}>
      <Sequence from={0} durationInFrames={90} name="Hero">
        <HeroReveal {...props} />
      </Sequence>
      <Sequence from={18} durationInFrames={72} name="SpecStrip">
        <SpecStrip accentColor={props.accentColor} />
      </Sequence>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="ElevenV3Flagship"
    component={ElevenV3FlagshipScene}
    durationInFrames={90}
    fps={30}
    width={1280}
    height={720}
    defaultProps={{
      headline: "Eleven v3 (alpha)",
      subline: "70 languages · HarfBuzz + Native Rattle",
      accentColor: "#8b5cf6",
      badgeText: "REMOTION-RATTLE P1–P3",
    }}
  />
);

registerRoot(Root);
