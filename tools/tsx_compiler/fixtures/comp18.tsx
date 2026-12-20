// comp18.tsx — MultiFolderRoot (standalone Root has a <Folder> with 2 <Composition>s)
import React from "react";
import {
  AbsoluteFill,
  Composition,
  Folder,
  interpolate,
  useCurrentFrame,
} from "remotion";

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const t = interpolate(frame, [0, 40], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const badgeY = interpolate(t, [0, 1], [24, 0]);
  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#0b1020",
        justifyContent: "center",
        alignItems: "center",
        gap: 18,
      }}
    >
      <div
        style={{
          paddingLeft: 22,
          paddingRight: 22,
          paddingTop: 8,
          paddingBottom: 8,
          borderRadius: 12,
          backgroundColor: "#f59e0b",
          color: "#1f2937",
          fontSize: 18,
          fontWeight: 700,
        }}
      >
        FOLDER / MARKETING
      </div>
      <div
        style={{
          color: "#f8fafc",
          fontSize: 56,
          fontWeight: 800,
          transform: `translateY(${badgeY}px)`,
        }}
      >
        MULTI FOLDER ROOT
      </div>
      <div style={{ color: "#94a3b8", fontSize: 20 }}>
        Two compositions registered inside one folder
      </div>
    </AbsoluteFill>
  );
};

const Badge: React.FC = () => {
  const frame = useCurrentFrame();
  const opacity = interpolate(frame, [0, 16], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#052e16",
        justifyContent: "center",
        alignItems: "center",
      }}
    >
      <div style={{ color: "#86efac", fontSize: 36, fontWeight: 800, opacity }}>
        MARKETING BADGE
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Folder name="Marketing">
    <Composition
      id="MultiFolderRoot"
      component={Main}
      durationInFrames={60}
      fps={30}
      width={640}
      height={360}
    />
    <Composition
      id="MultiFolderBadge"
      component={Badge}
      durationInFrames={40}
      fps={30}
      width={320}
      height={180}
    />
  </Folder>
);

export default Main;
