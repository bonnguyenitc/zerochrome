// comp09.tsx — RandomParticles
import React from "react";
import {
  AbsoluteFill,
  Composition,
  random,
  useCurrentFrame,
} from "remotion";

const COLORS = ["#38bdf8", "#a78bfa", "#34d399", "#fbbf24", "#fb7185", "#22d3ee"];

const Main: React.FC = () => {
  const frame = useCurrentFrame();
  const particles = new Array(42).fill(0).map((_, i) => {
    const baseX = random(`particle-x-${i}`) * 640;
    const baseY = random(`particle-y-${i}`) * 360;
    const speed = 0.4 + random(`particle-speed-${i}`) * 1.1;
    const drift = Math.sin(frame * 0.06 * speed + i) * 26;
    const size = 8 + Math.round(random(`particle-size-${i}`) * 30);
    const color = COLORS[Math.floor(random(`particle-color-${i}`) * COLORS.length)];
    const twinkle = 0.45 + 0.55 * Math.abs(Math.sin(frame * 0.12 + i * 1.7));
    const x = Math.round(baseX + drift - size / 2);
    const y = Math.round(((baseY - frame * speed + 360 * 4) % 360) - size / 2);
    return { x, y, size, color, twinkle };
  });

  return (
    <AbsoluteFill style={{ backgroundColor: "#050a16" }}>
      {particles.map((p, i) => (
        <div
          key={i}
          style={{
            position: "absolute",
            left: p.x,
            top: p.y,
            width: p.size,
            height: p.size,
            borderRadius: "50%",
            backgroundColor: p.color,
            opacity: p.twinkle,
          }}
        />
      ))}
      <div
        style={{
          position: "absolute",
          left: 24,
          top: 20,
          color: "#64748b",
          fontSize: 16,
          fontWeight: 700,
        }}
      >
        {`SEEDED PARTICLES · ${particles.length}`}
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="RandomParticles"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={640}
    height={360}
  />
);

export default Main;
