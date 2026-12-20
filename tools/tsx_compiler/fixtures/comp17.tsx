// comp17.tsx — TypographyPoster (Tailwind utility classes, portrait 1080x1920)
import React from "react";
import { AbsoluteFill, Composition } from "remotion";

const Main: React.FC = () => {
  return (
    <AbsoluteFill className="bg-[#0b1020] text-white flex flex-col justify-center items-center p-8">
      <div className="rounded-full px-10 py-4 bg-[#22c55e]">
        <div className="text-[#052e16] text-[34px] font-bold uppercase">
          TSX → NATIVE
        </div>
      </div>
      <div className="mt-10 text-[176px] font-bold text-white text-center uppercase">
        TYPE
      </div>
      <div className="text-[176px] font-bold text-cyan-400 text-center uppercase">
        POSTER
      </div>
      <div className="mt-8 text-slate-400 text-[34px] text-center">
        TAILWIND UTILITIES → YOGA FLEXBOX → RATTLE
      </div>
      <div className="mt-14 flex flex-row gap-6">
        <div className="w-[290px] h-[200px] rounded-2xl bg-[#1e293b] border border-cyan-400 flex flex-col justify-between p-6">
          <div className="text-cyan-400 text-[26px] font-bold">COMPILE</div>
          <div className="text-white text-[54px] font-bold">TSX</div>
        </div>
        <div className="w-[290px] h-[200px] rounded-2xl bg-[#1e293b] border border-violet-400 flex flex-col justify-between p-6">
          <div className="text-violet-400 text-[26px] font-bold">LAYOUT</div>
          <div className="text-white text-[54px] font-bold">YOGA</div>
        </div>
        <div className="w-[290px] h-[200px] rounded-2xl bg-[#1e293b] border border-amber-400 flex flex-col justify-between p-6">
          <div className="text-amber-400 text-[26px] font-bold">RASTER</div>
          <div className="text-white text-[54px] font-bold">NATIVE</div>
        </div>
      </div>
      <div className="mt-16 text-slate-500 text-[28px] uppercase">
        1080 × 1920 PORTRAIT
      </div>
    </AbsoluteFill>
  );
};

export const Root: React.FC = () => (
  <Composition
    id="TypographyPoster"
    component={Main}
    durationInFrames={90}
    fps={30}
    width={1080}
    height={1920}
  />
);

export default Main;
