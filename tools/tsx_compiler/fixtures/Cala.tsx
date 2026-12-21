import React from 'react';
import {AbsoluteFill,Composition,HtmlInCanvas,useCurrentFrame} from 'remotion';
import {duotone} from '@remotion/effects/duotone';
import {noise} from '@remotion/effects/noise';
import {vignette} from '@remotion/effects/vignette';

const abs={position:'absolute' as const};
const wave=(n:number)=>Math.sin(n*2*Math.PI);

export function Postcard() {
  const t=useCurrentFrame()/120;
  const x=214+40*wave(t);
  const y=206+2*wave(t*3);
  return <AbsoluteFill>
    <svg width={480} height={300} style={abs}>
      <rect x={14} y={14} width={452} height={272} fill="#f6b789"/>
      <rect x={14} y={14} width={452} height={86} fill="#e78365"/>
      <rect x={14} y={100} width={452} height={25} fill="#ee936d"/>
      <rect x={14} y={125} width={452} height={19} fill="#f3a778"/>
      <circle cx={332} cy={119+6*wave(t)} r={72} fill="#fff0ad"/>
      <path d="M14 151 L90 121 L128 128 L196 150 L235 143 L298 153 L366 112 L466 97 V188 H14Z" fill="#ad5360"/>
      <path d="M14 109 L67 126 L117 154 L150 150 L204 169 L239 177 L14 181Z" fill="#2f3456"/>
      <path d="M271 168 L326 148 L364 142 L411 107 L466 82 V185 H260Z" fill="#454165"/>
      <rect x={14} y={169} width={452} height={117} fill="#166478"/>
      <rect x={14} y={169} width={452} height={14} fill="#63a8a2"/>
      {Array.from({length:34},(_,i)=>{
        const w=6+(34-i)*(2+wave(i*0.45+t*2));
        return <rect key={i} x={332-w/2+15*wave(4*t+i*0.39)} y={170+i*3} width={w} height={2}
          fill={i%3===0?'#f9d585':'#e88751'}/>;
      })}
      {Array.from({length:29},(_,i)=>
        <rect key={i} x={62+i*43%191+11*wave(t+i*0.18)} y={182+(i*23)%92} width={8+i%16}
          height={2} fill={i%3===0?'#8dc9b9':'#2f8092'}/>)}
      <path d={`M${x} ${y} l-30 0 l30 -65 Z`} fill="#ffefc9"/>
      <path d={`M${x+4} ${y} l0 -55 l18 55 Z`} fill="#f25b33"/>
      <path d={`M${x-35} ${y+3} h63 l-9 8 h-45 Z`} fill="#192439"/>
      <path d="M14 185 L54 199 L60 218 L105 234 L130 261 L182 286 H14Z" fill="#162536"/>
      <path d="M345 286 L370 268 L413 259 L431 235 L466 224 V286Z" fill="#18263b"/>
      {Array.from({length:4},(_,i)=>{
        const cx=223+19*i+9*wave(t),cy=82-10*i+4*wave(t+i/3);
        return <path key={i} d={`M${cx-9} ${cy-2} q6 -2 9 2 q4 -6 10 -4 q-6 1 -10 8 Z`} fill="#22283f"/>;
      })}
    </svg>
    <div style={{...abs,left:32,top:29,fontWeight:700,fontSize:61,color:'#1d2841'}}>CALA</div>
    <div style={{...abs,left:33,top:252,fontFamily:'monospace',fontSize:13,fontWeight:700,color:'#fff2c9'}}>05 / 12</div>
  </AbsoluteFill>;
}

function Cala({print=false}:{print?:boolean}) {
  const frame=useCurrentFrame();
  const effects=[
    duotone({darkColor:'#101f47',lightColor:'#ffd588',disabled:!print}),
    vignette({amount:0.38}),
    noise({amount:0.08,seed:frame}),
  ];
  return <AbsoluteFill style={{backgroundColor:'#f6e9cd'}}>
    <HtmlInCanvas width={480} height={300} effects={effects}><Postcard/></HtmlInCanvas>
  </AbsoluteFill>;
}

export const Root=()=> <Composition id="Cala" component={Cala} width={480} height={300} fps={24} durationInFrames={120}/>;
