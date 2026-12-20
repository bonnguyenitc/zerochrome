// Root.tsx — standard Remotion v4 Root registering all 20 fixture compositions.
import React from "react";
import { Composition, Folder, registerRoot } from "remotion";

import HelloSpring from "./comp01";
import CountUp from "./comp02";
import SlideSequence from "./comp03";
import SeriesSequence from "./comp04";
import LoopingOrbit from "./comp05";
import FreezeFrame from "./comp06";
import StaggeredList from "./comp07";
import GridCards from "./comp08";
import RandomParticles from "./comp09";
import ImageReveal from "./comp10";
import AnimatedCircle from "./comp11";
import TextKaraoke from "./comp12";
import WaveBars from "./comp13";
import BezierPath from "./comp14";
import FadeTransition from "./comp15";
import DataChart from "./comp16";
import TypographyPoster from "./comp17";
import MultiFolderRoot from "./comp18";
import InputPropsBadge from "./comp19";
import ThreeDOrbitFallback from "./comp20";

export const Root: React.FC = () => {
  return (
    <>
      <Folder name="Marketing">
        <Composition
          id="TypographyPoster"
          component={TypographyPoster}
          durationInFrames={90}
          fps={30}
          width={1080}
          height={1920}
        />
        <Composition
          id="MultiFolderRoot"
          component={MultiFolderRoot}
          durationInFrames={60}
          fps={30}
          width={640}
          height={360}
        />
      </Folder>
      <Composition
        id="HelloSpring"
        component={HelloSpring}
        durationInFrames={90}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="CountUp"
        component={CountUp}
        durationInFrames={120}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="SlideSequence"
        component={SlideSequence}
        durationInFrames={120}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="SeriesSequence"
        component={SeriesSequence}
        durationInFrames={120}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="LoopingOrbit"
        component={LoopingOrbit}
        durationInFrames={90}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="FreezeFrame"
        component={FreezeFrame}
        durationInFrames={90}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="StaggeredList"
        component={StaggeredList}
        durationInFrames={120}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="GridCards"
        component={GridCards}
        durationInFrames={90}
        fps={30}
        width={800}
        height={450}
        defaultProps={{ title: "PIPELINE CARDS" }}
      />
      <Composition
        id="RandomParticles"
        component={RandomParticles}
        durationInFrames={90}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="ImageReveal"
        component={ImageReveal}
        durationInFrames={90}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="AnimatedCircle"
        component={AnimatedCircle}
        durationInFrames={90}
        fps={30}
        width={480}
        height={480}
      />
      <Composition
        id="TextKaraoke"
        component={TextKaraoke}
        durationInFrames={120}
        fps={30}
        width={1080}
        height={1920}
      />
      <Composition
        id="WaveBars"
        component={WaveBars}
        durationInFrames={90}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="BezierPath"
        component={BezierPath}
        durationInFrames={90}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="FadeTransition"
        component={FadeTransition}
        durationInFrames={75}
        fps={30}
        width={1920}
        height={1080}
      />
      <Composition
        id="DataChart"
        component={DataChart}
        durationInFrames={100}
        fps={30}
        width={800}
        height={450}
        defaultProps={{
          data: [42, 68, 35, 90, 55, 73],
          title: "QUARTERLY MOMENTUM",
          accent: "#38bdf8",
        }}
      />
      <Composition
        id="InputPropsBadge"
        component={InputPropsBadge}
        durationInFrames={60}
        fps={30}
        width={640}
        height={360}
        defaultProps={{ title: "DEFAULT BADGE", accent: "#3b82f6" }}
      />
      <Composition
        id="ThreeDOrbitFallback"
        component={ThreeDOrbitFallback}
        durationInFrames={90}
        fps={30}
        width={640}
        height={360}
      />
    </>
  );
};

registerRoot(Root);

export default Root;
