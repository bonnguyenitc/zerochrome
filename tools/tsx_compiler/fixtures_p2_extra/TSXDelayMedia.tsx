// TSXDelayMedia — delayRender()/continueRender() async barrier
// The component schedules a 25ms async load via delayRender(); the Tier A
// async frame renderer waits for continueRender(), then re-renders the tree
// with the loaded data.
import React from "react";
import {
  AbsoluteFill,
  Composition,
  continueRender,
  delayRender,
  useCurrentFrame,
} from "remotion";

type LoadedData = {
  label: string;
  tone: string;
};

let loadedData: LoadedData | null = null;

const Main: React.FC = () => {
  const frame = useCurrentFrame();

  if (loadedData === null) {
    const handle = delayRender("simulate loading async data (setTimeout 25ms)");
    setTimeout(() => {
      loadedData = { label: "DELAYED DATA READY", tone: "#34d399" };
      continueRender(handle);
    }, 25);
    return (
      <AbsoluteFill
        style={{
          backgroundColor: "#0b1020",
          justifyContent: "center",
          alignItems: "center",
        }}
      >
        <div style={{ color: "#94a3b8", fontSize: 24 }}>LOADING...</div>
      </AbsoluteFill>
    );
  }

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0b1020",
        justifyContent: "center",
        alignItems: "center",
        gap: 12,
      }}
    >
      <div style={{ color: loadedData.tone, fontSize: 40, fontWeight: 800 }}>
        {loadedData.label}
      </div>
      <div style={{ color: "#94a3b8", fontSize: 18 }}>{`FRAME ${frame}`}</div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="TSXDelayMedia"
    component={Main}
    durationInFrames={30}
    fps={30}
    width={480}
    height={270}
  />
);

export default Main;
