// comp03.tsx — SlideSequence (tests negative `from` and nested Sequences)
import React from "react";
import {
  AbsoluteFill,
  Composition,
  Sequence,
  interpolate,
  useCurrentFrame,
} from "remotion";

const SlideCard: React.FC<{ label: string; color: string; sub: string }> = ({
  label,
  color,
  sub,
}) => {
  const frame = useCurrentFrame();
  const x = interpolate(frame, [0, 16], [120, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const opacity = interpolate(frame, [0, 12], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill style={{ justifyContent: "center", alignItems: "center" }}>
      <div
        style={{
          width: 460,
          height: 160,
          borderRadius: 22,
          backgroundColor: color,
          display: "flex",
          flexDirection: "column",
          justifyContent: "center",
          alignItems: "center",
          transform: `translateX(${x}px)`,
          opacity,
        }}
      >
        <div style={{ color: "#ffffff", fontSize: 44, fontWeight: 800 }}>
          {label}
        </div>
        <div style={{ color: "#e2e8f0", fontSize: 18, marginTop: 8 }}>{sub}</div>
      </div>
    </AbsoluteFill>
  );
};

const PreRoll: React.FC = () => {
  const frame = useCurrentFrame();
  return (
    <div
      style={{
        position: "absolute",
        top: 24,
        left: 24,
        paddingLeft: 16,
        paddingRight: 16,
        paddingTop: 8,
        paddingBottom: 8,
        borderRadius: 10,
        backgroundColor: "#f59e0b",
        color: "#0b1020",
        fontSize: 16,
        fontWeight: 700,
      }}
    >
      {`PRE-ROLL local ${frame}`}
    </div>
  );
};

const Main: React.FC = () => {
  return (
    <AbsoluteFill style={{ backgroundColor: "#0b1220" }}>
      <Sequence from={-5} durationInFrames={30} name="Preroll">
        <PreRoll />
      </Sequence>
      <Sequence from={20} durationInFrames={42} name="MainSlide">
        <SlideCard label="SLIDE ONE" color="#2563eb" sub="global 20..62" />
        <Sequence from={10} durationInFrames={18} name="NestedSlide">
          <AbsoluteFill
            style={{ justifyContent: "flex-end", alignItems: "center" }}
          >
            <div
              style={{
                marginBottom: 34,
                paddingLeft: 18,
                paddingRight: 18,
                paddingTop: 8,
                paddingBottom: 8,
                borderRadius: 10,
                backgroundColor: "#22c55e",
                color: "#052e16",
                fontSize: 16,
                fontWeight: 700,
              }}
            >
              NESTED SEQUENCE
            </div>
          </AbsoluteFill>
        </Sequence>
      </Sequence>
      <Sequence from={70} durationInFrames={40} name="Outro">
        <SlideCard label="SLIDE TWO" color="#7c3aed" sub="global 70..110" />
      </Sequence>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="SlideSequence"
    component={Main}
    durationInFrames={120}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
