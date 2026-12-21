import React from 'react';
import {AbsoluteFill, Artifact, Composition, Marker, Sequence, Solid, useCurrentFrame, useVideoConfig} from 'remotion';
import {makeTransform, rotate, translateY} from '@remotion/animation-utils';
import {parseVtt} from '@remotion/captions';
import {noise2D} from '@remotion/noise';
import {evolvePath} from '@remotion/paths';
import {Star} from '@remotion/shapes';

const vtt = `WEBVTT

00:00:00.000 --> 00:00:01.000
01 / LISTEN

00:00:01.000 --> 00:00:02.000
02 / REPLY
`;
const {captions} = parseVtt({input: vtt});

const trace = 'M 42 198 L 154 198 L 184 170 L 213 224 L 243 135 L 273 198 L 430 198';
const Signal = ({exportFiles = false}: {exportFiles?: boolean}) => {
  const frame = useCurrentFrame();
  const {fps, width, height} = useVideoConfig();
  const ms = 1000 * frame / fps;
  const cue = captions.find((c) => c.startMs <= ms && ms < c.endMs);
  return <AbsoluteFill>
    {exportFiles && frame === 0 ? <Artifact filename="captions/signal.vtt" content={vtt} /> : null}
    {exportFiles && frame === 30 ? <Artifact filename="poster.png" content={Artifact.Thumbnail} /> : null}
    <Solid width={width} height={height} color="#11192c" />
    <Marker from={0} name="Trace">Signal starts</Marker>
    <Sequence from={30} layout="none">
      <Marker from={0} durationInFrames={12} color="#ff754a">Reply</Marker>
    </Sequence>
    <div style={{position: 'absolute', left: 42, top: 46, color: '#faf6ea', fontSize: 38}}>
      {cue?.text}
    </div>
    <svg width={width} height={height} style={{position: 'absolute'}}>
      <path d={trace} fill="none" stroke="#65edbc" strokeWidth={4}
        {...evolvePath(Math.min(frame / 30, 1), trace)} />
    </svg>
    <Star points={6} innerRadius={25} outerRadius={60} fill="#ff754a"
      style={{position: 'absolute', left: 465, top: 112,
        transform: makeTransform([translateY(8 * noise2D('signal', frame / fps, 0)), rotate(frame * 2)])}} />
  </AbsoluteFill>;
};

export const Root = () => <Composition id="Signal" component={Signal}
  width={640} height={360} fps={30} durationInFrames={60} />;
