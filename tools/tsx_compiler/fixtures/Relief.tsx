// Twelve looping studies of depth. Render with the optional preview and
// shader packages. Each marker covers the actual two-texture overlap.
import React from 'react';
import {AbsoluteFill, Audio, Composition, Marker, useCurrentFrame} from 'remotion';
import {fitText} from '@remotion/layout-utils';
import {TransitionSeries as T, linearTiming} from '@remotion/transitions';
import {blurSlide} from '@remotion/transitions/blur-slide';
import {bookFlip} from '@remotion/transitions/book-flip';
import {crossZoom} from '@remotion/transitions/cross-zoom';
import {crosswarp} from '@remotion/transitions/crosswarp';
import {dissolve} from '@remotion/transitions/dissolve';
import {dreamyZoom} from '@remotion/transitions/dreamy-zoom';
import {filmBurn} from '@remotion/transitions/film-burn';
import {linearBlur} from '@remotion/transitions/linear-blur';
import {ripple} from '@remotion/transitions/ripple';
import {swap} from '@remotion/transitions/swap';
import {zoomBlur} from '@remotion/transitions/zoom-blur';
import {zoomInOut} from '@remotion/transitions/zoom-in-out';

const step=36, overlap=14;
const timing=linearTiming({durationInFrames:overlap});
const panels = [
  ['KNOT', '#e9e4d9','#172124','#172124','#ff562f', 'Blur slide', blurSlide({direction:'from-right'})],
  ['FOLD', '#1835bd','#e5ff92','#0a154a','#f2ff87', 'Book flip', bookFlip({direction:'from-right'})],
  ['TIDE', '#e997bf','#28182c','#3d1247','#fff4d5', 'Cross zoom', crossZoom({strength:0.4})],
  ['LOOP', '#172123','#ffdf92','#542163','#f5bafb', 'Crosswarp', crosswarp()],
  ['WAVE', '#ddff7d','#143332','#052e39','#2094b9', 'Dissolve', dissolve({hotColor:'#fffaac',spreadColor:'#ff4525'})],
  ['ORBIT','#eb462a','#241c21','#331c63','#ffc398', 'Dreamy zoom', dreamyZoom({scale:1.3,rotation:8})],
  ['HELIX','#331659','#fff1b8','#d5394a','#ffdd68', 'Film burn', filmBurn({seed:4})],
  ['COIL', '#f9eebb','#212226','#001778','#506bff', 'Linear blur', linearBlur({intensity:0.12})],
  ['PULSE','#222328','#e4e8ee','#005e65','#99ffe7', 'Ripple', ripple({amplitude:45,speed:24})],
  ['ARCH', '#adc9fc','#1e2134','#5d295d','#f56031', 'Swap', swap({reflection:0.2,perspective:0.3,depth:2.5})],
  ['LACE', '#ffe45c','#242423','#321e50','#cf4079', 'Zoom blur', zoomBlur({rotation:0.8})],
  ['FLUX', '#224035','#e1fadf','#12867d','#dfed76', 'Zoom in / out', zoomInOut()],
] as const;

const abs={position:'absolute' as const};
const mono={...abs,fontFamily:'monospace',fontWeight:700,fontSize:16};
const two=(n:number)=>String(n).padStart(2,'0');
const {sin,cos,PI}=Math;
const palette=(dark:string,light:string)=>Array.from({length:64},(_,i)=>{
  const channels=[1,3,5].map(k=>{
    const a=parseInt(dark.slice(k,k+2),16), b=parseInt(light.slice(k,k+2),16);
    return Math.round(a+(b-a)*i/63);
  });
  return 'rgb('+channels.join(',')+')';
});

function Plate({index}:{index:number}) {
  const f=useCurrentFrame()-(index===0?0:overlap);
  const n=index%panels.length;
  const [word,paper,ink,dark,light]=panels[n];
  const {fontSize}=fitText({text:word,withinWidth:387,fontFamily:'Arial',fontWeight:'700'});
  const sizePx=Math.min(151,Math.floor(fontSize));
  const colors=palette(dark,light);
  const angle=f*0.022+n*0.57;
  const lobe=3+n%5, twist=1+n%3;
  // A perspective projection of discs along a toroidal curve. Draw from
  // back to front so the moving lobes pass through the central opening.
  const discs=Array.from({length:156},(_,i)=>{
    const t=2*PI*i/156;
    const a=twist*t+angle;
    const b=lobe*t-1.8*angle;
    const r=130+43*cos(b);
    const x=r*cos(a), y=r*sin(a), z=84*sin(b);
    const tilt=0.55+0.4*sin(2*angle);
    const depth=y*sin(tilt)+z*cos(tilt);
    const s=790/(790-depth);
    const size=(29+11*cos(2*t+angle))*s;
    const k=0.55+0.42*sin(t*lobe*2+angle*2);
    return {i,x:685+x*s*1.06,y:224+(y*cos(tilt)-z*sin(tilt))*s*0.96,z:depth,size,k};
  }).sort((a,b)=>a.z-b.z);
  return <AbsoluteFill style={{backgroundColor:paper,color:ink}}>
    <div style={{...mono,top:38,left:45}}>MOTION STUDIES</div>
    <div style={{...mono,top:38,left:347}}>FIG. {two(n+1)}</div>
    <div style={{...abs,top:215-sizePx/2,left:35,fontFamily:'Arial',fontSize:sizePx,fontWeight:700}}>{word}</div>
    <div style={{...mono,top:389,left:45}}>RELIEF   /   VOL. 01</div>
    <svg width={960} height={450} style={abs}>
      {discs.map(({i,x,y,size,k})=><g key={i}>
        <circle cx={x} cy={y} r={size} fill={dark}/>
        <circle cx={x-1} cy={y-1} r={size-2} fill={colors[Math.round(63*k)]}/>
        <circle cx={x-0.15*size} cy={y-0.16*size} r={0.69*size} fill={colors[Math.round(24+39*k)]}/>
        <circle cx={x-0.24*size} cy={y-0.27*size} r={0.34*size} fill={light}/>
      </g>)}
    </svg>
  </AbsoluteFill>;
}

function Relief({audio}:{audio?:string}) {
  const frame=useCurrentFrame();
  const index=Math.floor(frame/step);
  const local=frame%step;
  const series:React.ReactNode[]=[];
  panels.forEach((panel,i)=>{
    series.push(<T.Sequence key={'panel'+i} durationInFrames={i===0?step:step+overlap}><Plate index={i}/></T.Sequence>);
    series.push(<T.Transition key={'effect'+i} presentation={panel[6]} timing={timing}/>);
  });
  series.push(<T.Sequence key="return" durationInFrames={overlap}><Plate index={panels.length}/></T.Sequence>);
  return <AbsoluteFill style={{backgroundColor:'#151517'}}>
    {audio?<Audio src={audio}/>:null}
    {panels.map((p,i)=><Marker key={i} name={p[5]} from={(i+1)*step-overlap} durationInFrames={overlap}/>)}
    <T style={{height:450,overflow:'hidden'}}>{series}</T>
    <div style={{...abs,left:0,top:450,width:960,height:90,backgroundColor:'#151517',color:'#f5f5f1'}}>
      <div style={{...mono,top:36,left:45,color:'#c6f678'}}>{two(index+1)}</div>
      <div style={{...abs,top:27,left:86,fontSize:29,fontWeight:700}}>{panels[index][5]}</div>
      {panels.map((_,i)=><div key={i} style={{...abs,top:42,left:342+32*i,width:25,height:6,backgroundColor:i<index?'#f5f5f1':'#49494c'}}>
        {i===index?<div style={{...abs,width:25*(local+1)/step,height:6,backgroundColor:'#c6f678'}}/>:null}
      </div>)}
      <div style={{...abs,top:31,left:778,fontSize:23,fontWeight:700}}>ZeroChrome</div>
    </div>
  </AbsoluteFill>;
}

export const Root=()=> <Composition id="Relief" component={Relief}
  width={960} height={540} fps={24} durationInFrames={step*panels.length}/>;
