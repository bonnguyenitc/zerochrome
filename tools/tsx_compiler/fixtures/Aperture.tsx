import React from 'react';
import {AbsoluteFill, Composition, Marker, useCurrentFrame, useVideoConfig} from 'remotion';
import {TransitionSeries as Series, linearTiming} from '@remotion/transitions';
import {clockWipe} from '@remotion/transitions/clock-wipe';
import {iris} from '@remotion/transitions/iris';
import {pushCut} from '@remotion/transitions/push-cut';
import {cube} from '@remotion/transitions/cube';
import {flip} from '@remotion/transitions/flip';

const themes = [
  {title:'Orbit', paper:'#efece2', ink:'#17251f', accent:'#fa4d26', faint:'#cecfc3'},
  {title:'Sweep', paper:'#122423', ink:'#edeee4', accent:'#d3f96a', faint:'#344744'},
  {title:'Iris', paper:'#f9562f', ink:'#1e1b21', accent:'#ffffff', faint:'#e34423'},
];
const tau = Math.PI*2;
const point = (angle:number,r:number) => [685+Math.sin(angle)*r,270-Math.cos(angle)*r];
const absolute = {position:'absolute' as const};
const mono = {fontFamily:'monospace',fontSize:15,fontWeight:700};

function Study({index}:{index:number}) {
  const frame = useCurrentFrame();
  const t = frame/71;
  const {paper,ink,accent,faint,title} = themes[index];
  const pulse = Math.sin(t*tau);
  const turn = tau*(t+index/3);
  const dots = Array.from({length:48},(_,i)=>{
    const a = tau*i/48;
    const r = index===0 ? 141+28*Math.sin(a*3+turn)
      : index===1 ? 47+i*2.65 : 112+54*Math.cos(5*a-turn*2);
    const [x,y] = point(a+turn*0.4,r);
    return <circle key={i} cx={x} cy={y} r={2+i/12} fill={i<32?ink:accent}/>;
  });
  const [hx,hy] = point(turn,180);
  return <AbsoluteFill style={{backgroundColor:paper,color:ink}}>
    <div style={{...absolute,top:40,left:46,fontWeight:700,fontSize:23}}>ZeroChrome</div>
    <div style={{...absolute,top:44,left:800,...mono}}>0{index+1} / 03</div>
    <div style={{...absolute,top:170,left:46,...mono}}>MOTION STUDY</div>
    <div style={{...absolute,top:192,left:40,fontSize:106,fontWeight:700}}>{title}</div>
    <div style={{...absolute,top:346,left:46,width:312,height:2,backgroundColor:faint}}/>
    <div style={{...absolute,top:346,left:46,width:312*t,height:2,backgroundColor:ink}}/>
    <div style={{...absolute,top:362,left:46,...mono}}>FRAME  {String(frame+1).padStart(2,'0')} / 72</div>
    <svg width={960} height={540} style={absolute}>
      <circle cx={685} cy={270} r={180} fill="none" stroke={faint} strokeWidth={2}/>
      {Array.from({length:60},(_,i)=>{
        const [x,y] = point(i*tau/60,i%5===0?189:197);
        const [u,v] = point(i*tau/60,201);
        return <line key={i} x1={x} y1={y} x2={u} y2={v} stroke={ink} strokeWidth={i%5===0?3:1}/>;
      })}
      <circle cx={685} cy={270} r={74+18*pulse} fill="none" stroke={faint} strokeWidth={2}/>
      {dots}
      <line x1={685} y1={270} x2={hx} y2={hy} stroke={accent} strokeWidth={4}/>
      <circle cx={hx} cy={hy} r={12} fill={accent}/>
      <circle cx={685} cy={270} r={15} fill={ink}/>
      <circle cx={685} cy={270} r={6} fill={paper}/>
    </svg>
    <div style={{...absolute,top:485,left:46,...mono}}>960 × 540   /   30 FPS</div>
    <div style={{...absolute,top:485,left:800,...mono}}>06 SEC</div>
  </AbsoluteFill>;
}

function Aperture({variant = 'radial'}: {variant?: 'radial' | 'push' | '3d'}) {
  const {width,height} = useVideoConfig();
  const timing = linearTiming({durationInFrames:18});
  const spatial = variant === '3d';
  const first = spatial ? cube({direction:'from-right', perspective:1350}) : variant === 'push' ? pushCut({
    cutProgress: 0.5, outgoingScale: 1.14, incomingStartScale: 1.14, incomingEndScale: 1,
    transformOrigin: '685px 270px', flashFrames: 3,
  }) : clockWipe({width,height});
  const second = spatial ? flip({direction:'from-bottom', perspective:1100}) : iris({width,height});
  return <AbsoluteFill style={spatial ? {backgroundColor:'#0d1617'} : undefined}>
    {spatial ? <svg width={width} height={height} style={absolute}>
      {Array.from({length:16},(_,i)=>
        <circle key={i} cx={480} cy={270} r={i*36+16} stroke="#20302f" strokeWidth={1} fill="none"/>)}
      <circle cx={480} cy={270} r={6} fill="#d3f96a"/>
    </svg> : null}
    <Marker from={54} durationInFrames={18} name={spatial ? 'Cube' : variant === 'push' ? 'Push cut' : 'Clock wipe'}/>
    <Marker from={108} durationInFrames={18} name={spatial ? 'Flip' : 'Iris'}/>
    <Series>
      <Series.Sequence durationInFrames={72}><Study index={0}/></Series.Sequence>
      <Series.Transition timing={timing} presentation={first}/>
      <Series.Sequence durationInFrames={72}><Study index={1}/></Series.Sequence>
      <Series.Transition timing={timing} presentation={second}/>
      <Series.Sequence durationInFrames={72}><Study index={2}/></Series.Sequence>
    </Series>
  </AbsoluteFill>;
}

export const Root = ()=><Composition id="Aperture" component={Aperture}
  width={960} height={540} fps={30} durationInFrames={180}/>;
