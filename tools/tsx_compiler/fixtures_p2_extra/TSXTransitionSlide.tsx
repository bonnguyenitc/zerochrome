// TSXTransitionSlide — <TransitionSeries> slide from right (32 + 32 - 12 = 52 frames)
import React from "react";
import { AbsoluteFill, Composition } from "remotion";
import {
  TransitionSeries,
  linearTiming,
  slide,
} from "@remotion/transitions";

const Scenes: React.FC = () => {
  return (
    <TransitionSeries>
      <TransitionSeries.Sequence durationInFrames={32}>
        <AbsoluteFill style={{ backgroundColor: "#16a34a" }}>
          <div
            style={{
              position: "absolute",
              left: 440,
              top: 130,
              width: 120,
              height: 100,
              backgroundColor: "#22d3ee",
            }}
          />
        </AbsoluteFill>
      </TransitionSeries.Sequence>
      <TransitionSeries.Transition
        presentation={slide({ direction: "from-right" })}
        timing={linearTiming({ durationInFrames: 12 })}
      />
      <TransitionSeries.Sequence durationInFrames={32}>
        <AbsoluteFill style={{ backgroundColor: "#7c3aed" }}>
          <div
            style={{
              position: "absolute",
              left: 40,
              top: 130,
              width: 120,
              height: 100,
              backgroundColor: "#fde047",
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
    id="TSXTransitionSlide"
    component={Main}
    durationInFrames={52}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
