// RootExtra.tsx — standard Remotion v4 Root registering the 8 P2 blueprint-extra compositions.
import React from "react";
import { Composition, Folder, Still, registerRoot } from "remotion";

import TSXTransitionFade from "./TSXTransitionFade";
import TSXTransitionSlide from "./TSXTransitionSlide";
import TSXColorInterp from "./TSXColorInterp";
import TSXFitText from "./TSXFitText";
import TSXZodSchema, { schema as zodSchema } from "./TSXZodSchema";
import TSXCalculateMetadata, {
  calculateMetadata,
  defaultProps as calculateMetadataDefaults,
} from "./TSXCalculateMetadata";
import TSXStillCard from "./TSXStillCard";
import TSXDelayMedia from "./TSXDelayMedia";

export const RootExtra: React.FC = () => {
  return (
    <Folder name="P2Extra">
      <Composition
        id="TSXTransitionFade"
        component={TSXTransitionFade}
        durationInFrames={50}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="TSXTransitionSlide"
        component={TSXTransitionSlide}
        durationInFrames={52}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="TSXColorInterp"
        component={TSXColorInterp}
        durationInFrames={60}
        fps={30}
        width={640}
        height={360}
      />
      <Composition
        id="TSXFitText"
        component={TSXFitText}
        durationInFrames={30}
        fps={30}
        width={640}
        height={360}
        defaultProps={{ title: "BUILDING NATIVE VIDEO PIPELINES" }}
      />
      <Composition
        id="TSXZodSchema"
        component={TSXZodSchema}
        schema={zodSchema}
        durationInFrames={60}
        fps={30}
        width={640}
        height={360}
        defaultProps={{ title: "ZOD OK", accent: "#38bdf8", count: 5 }}
      />
      <Composition
        id="TSXCalculateMetadata"
        component={TSXCalculateMetadata}
        calculateMetadata={calculateMetadata}
        defaultProps={calculateMetadataDefaults}
        durationInFrames={60}
        fps={30}
        width={640}
        height={360}
      />
      <Still
        id="TSXStillCard"
        component={TSXStillCard}
        width={640}
        height={360}
        fps={30}
        defaultProps={{}}
      />
      <Composition
        id="TSXDelayMedia"
        component={TSXDelayMedia}
        durationInFrames={30}
        fps={30}
        width={480}
        height={270}
      />
    </Folder>
  );
};

registerRoot(RootExtra);

export default RootExtra;
