// TSXTransitionFade — <TransitionSeries> crossfade (30 + 30 - 10 = 50 frames)
import React from "react";
import { AbsoluteFill, Composition } from "remotion";
import {
  TransitionSeries,
  fade,
  linearTiming,
} from "@remotion/transitions";

const Scenes: React.FC = () => {
  return (
    <TransitionSeries>
      <TransitionSeries.Sequence durationInFrames={30}>
        <AbsoluteFill
          style={{
            backgroundColor: "#dc2626",
            justifyContent: "center",
            alignItems: "center",
          }}
        >
          <div
            style={{
              width: 120,
              height: 120,
              borderRadius: 24,
              backgroundColor: "#fecaca",
            }}
          />
        </AbsoluteFill>
      </TransitionSeries.Sequence>
      <TransitionSeries.Transition
        presentation={fade()}
        timing={linearTiming({ durationInFrames: 10 })}
      />
      <TransitionSeries.Sequence durationInFrames={30}>
        <AbsoluteFill
          style={{
            backgroundColor: "#2563eb",
            justifyContent: "center",
            alignItems: "center",
          }}
        >
          <div
            style={{
              width: 120,
              height: 120,
              borderRadius: 24,
              backgroundColor: "#bfdbfe",
            }}
          />
        </AbsoluteFill>
      </TransitionSeries.Sequence>
    </TransitionSeries>
  );
};

const Main: React.FC = () => {
  return (
    <AbsoluteFill style={{ backgroundColor: "#0b1020" }}>
      <Scenes />
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="TSXTransitionFade"
    component={Main}
    durationInFrames={50}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
