// TSXCalculateMetadata — async calculateMetadata() resolves duration + width from props
import React from "react";
import {
  AbsoluteFill,
  Composition,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

type Props = {
  seconds: number;
  wide?: boolean;
};

export const defaultProps: Props = {
  seconds: 2,
  wide: false,
};

const Main: React.FC<Props> = ({ seconds }) => {
  const frame = useCurrentFrame();
  const { width, height, fps, durationInFrames } = useVideoConfig();
  const pct = Math.round((frame / Math.max(1, durationInFrames - 1)) * 100);
  const barW = Math.round((Math.max(0, width - 120) * pct) / 100);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0f766e",
        padding: 40,
        justifyContent: "center",
        gap: 16,
      }}
    >
      <div style={{ color: "#ccfbf1", fontSize: 20, fontWeight: 700 }}>
        CALCULATE METADATA
      </div>
      <div style={{ color: "#ffffff", fontSize: 54, fontWeight: 800 }}>
        {`${width}×${height} @${fps}FPS`}
      </div>
      <div style={{ color: "#99f6e4", fontSize: 26 }}>
        {`${durationInFrames} FRAMES · ${seconds}S · FRAME ${frame}`}
      </div>
      <div
        style={{
          display: "flex",
          flexDirection: "row",
          width: Math.max(0, width - 120),
          height: 22,
          backgroundColor: "#115e59",
          borderRadius: 11,
          overflow: "hidden",
        }}
      >
        <div
          style={{
            width: barW,
            height: 22,
            backgroundColor: "#5eead4",
            borderRadius: 11,
          }}
        />
      </div>
    </AbsoluteFill>
  );
};

export const calculateMetadata = async ({
  props,
  defaultProps: defaults,
}: {
  props: Partial<Props>;
  defaultProps: Props;
}) => {
  const seconds = props.seconds ?? defaults.seconds;
  const wide = props.wide ?? defaults.wide;
  // Simulate an async metadata resolver (e.g. probing a remote asset).
  await Promise.resolve();
  return {
    durationInFrames: Math.round(seconds * 30),
    width: wide ? 960 : 640,
    height: 360,
  };
};

export const Root: React.FC = () => (
  <Composition
    id="TSXCalculateMetadata"
    component={Main}
    calculateMetadata={calculateMetadata}
    defaultProps={defaultProps}
    durationInFrames={60}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
