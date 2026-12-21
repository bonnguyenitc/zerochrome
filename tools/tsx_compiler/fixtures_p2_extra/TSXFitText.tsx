// TSXFitText — @remotion/layout-utils fitText / measureText / fitTextOnNLines
import React from "react";
import {
  AbsoluteFill,
  Composition,
  useCurrentFrame,
} from "remotion";
import {
  fitText,
  fitTextOnNLines,
  measureText,
} from "@remotion/layout-utils";

const DEFAULT_TITLE = "BUILDING NATIVE VIDEO PIPELINES";
const SUBTITLE = "TSX TO RATTLE FRAMES ZERO BROWSER";
const headline = { fontFamily: "sans-serif", fontWeight: 800 };
const subtitle = { fontFamily: "sans-serif", fontWeight: 700 };

type Props = {
  title: string;
};

const Main: React.FC<Props> = ({ title = DEFAULT_TITLE }) => {
  const frame = useCurrentFrame();
  // fitText returns a number-like fontSize (usable directly in style and math).
  const fontSize = fitText({ ...headline, text: title, withinWidth: 500, maxFontSize: 72 });
  const measured = measureText({ ...headline, text: title, fontSize });
  const fitted = fitTextOnNLines({
    ...subtitle,
    text: SUBTITLE,
    maxLines: 2,
    maxBoxWidth: 360,
    maxFontSize: 26,
  });

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0b1020",
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      <div
        style={{
          width: 540,
          height: 170,
          borderRadius: 24,
          backgroundColor: "#111c33",
          display: "flex",
          justifyContent: "center",
          alignItems: "center",
        }}
      >
        <div
          style={{
            width: 500,
            color: "#ffffff",
            fontSize,
            ...headline,
            textAlign: "center",
          }}
        >
          {title}
        </div>
      </div>
      <div
        style={{
          width: 360,
          marginTop: 16,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: 2,
        }}
      >
        {fitted.lines.map((line, i) => (
          <div
            key={i}
            style={{
              color: "#38bdf8",
              fontSize: fitted.fontSize,
              ...subtitle,
              textAlign: "center",
            }}
          >
            {line}
          </div>
        ))}
      </div>
      <div style={{ marginTop: 10, color: "#64748b", fontSize: 14 }}>
        {`${title.length} CHARS · ${Math.round(fontSize)}PX · W ${Math.round(measured.width)} · F ${frame}`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="TSXFitText"
    component={Main}
    durationInFrames={30}
    fps={30}
    width={640}
    height={360}
    defaultProps={{ title: DEFAULT_TITLE }}
  />
);

export default Main;
