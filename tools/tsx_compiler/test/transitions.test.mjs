import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {createSession} from '../src/compiler.mjs';

const require = createRequire(import.meta.url);
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');
const R = require('remotion');
const T = require('@remotion/transitions');
const {VideoContext} = require(path.join(path.dirname(require.resolve('remotion')),'use-video.js'));
const video = {id:'Scene',fps:30,width:80,height:50,durationInFrames:45};

function project(t, body) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'zc-transitions-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const file = path.join(dir,'Scene.tsx');
  fs.writeFileSync(file,`import React from 'react';
    import * as R from 'remotion';
    import * as T from '@remotion/transitions';
    import {TransitionSeries as S,linearTiming} from '@remotion/transitions';
    import {wipe} from '@remotion/transitions/wipe';
    import {fade} from '@remotion/transitions/fade';
    import {slide} from '@remotion/transitions/slide';
    ${body}
    export const Root = () => <R.Composition {...${JSON.stringify(video)}} component={Scene}/>;`);
  return createSession(file,{ttf:false,cacheDir:path.join(dir,'cache')});
}

// Run the same tree against React and Remotion itself. Recording the hook
// values from mounted children distinguishes hidden clips from zero opacity.
function reference(frame, children) {
  const {Internals:I} = R;
  const h = React.createElement;
  return renderToStaticMarkup(h(I.RemotionEnvironmentContext.Provider,
    {value:{isRendering:true,isStudio:false,isPlayer:false}},
    h(I.CanUseRemotionHooksProvider,null,h(VideoContext.Provider,{value:video},
      h(I.TimelineContext.Provider,{value:{frame:{Scene:frame}}},children)))));
}

function timeline(React,R,T,record,mode) {
  const h = React.createElement;
  const S = T.TransitionSeries;
  const Probe = ({name})=>{
    record({name,frame:R.useCurrentFrame(),...T.useTransitionProgress()});
    return null;
  };
  const seq = (name,durationInFrames,props)=>h(S.Sequence,{durationInFrames,...props},h(Probe,{name}));
  const transition = durationInFrames=>h(S.Transition,{timing:T.linearTiming({durationInFrames})});
  const overlay = h(S.Overlay,{durationInFrames:5,offset:1},h(Probe,{name:'overlay'}));
  switch (mode) {
    case 'overlap':
      return h(S,null,seq('a',12),transition(4),seq('b',6),transition(4),seq('c',14));
    case 'edge transitions':
      return h(S,null,transition(3),seq('a',10),transition(5));
    case 'overlay':
      return h(S,null,seq('a',10),overlay,seq('b',14));
    case 'track and speed':
      return h(R.Track,{from:2,durationInFrames:30},h(S,{from:1},
        seq('a',18,{playbackRate:2}),transition(4),seq('b',12,{trimBefore:2,playbackRate:f=>f<2?1:2})));
    case 'offset':
      return h(S,null,seq('a',10,{offset:2}),transition(3),seq('b',12,{offset:1}));
    case 'outside':
      return h(Probe,{name:'outside'});
  }
}

for (const mode of ['overlap','edge transitions','overlay','track and speed','offset','outside']) {
  test('upstream timeline and progress match for '+mode,t=>{
    const session = project(t,`${timeline.toString()}
      const Scene=()=>timeline(React,R,T,R.getInputProps().record,${JSON.stringify(mode)});`);
    for (let frame=0;frame<27;frame++) {
      const actual = [], expected = [];
      reference(frame,timeline(React,R,T,value=>expected.push(value),mode));
      session.renderSceneIR(frame,'Scene',{record:value=>actual.push(value)});
      assert.deepEqual(actual,expected,'at frame '+frame);
    }
  });
}

const pair = (t,presentation) => project(t,`const Scene=()=> <S>
  <S.Sequence durationInFrames={12}>
    <R.AbsoluteFill style={{backgroundColor:'#880000'}}/>
    <R.AbsoluteFill style={{top:10,height:15,backgroundColor:'#770000'}}/>
  </S.Sequence>
  <S.Transition timing={linearTiming({durationInFrames:4})} ${presentation}/>
  <S.Sequence durationInFrames={12}>
    <R.AbsoluteFill style={{backgroundColor:'#008800'}}/>
    <R.AbsoluteFill style={{top:10,height:15,backgroundColor:'#007700'}}/>
  </S.Sequence>
</S>`);

// Evaluate only solid rectangles and native clip state, rejecting unexpected
// operations so a change in drawing primitives can't silently hide a failure.
function sample(ops,x,y) {
  const inBox = op=>x>=op.x && x<op.x+op.w && y>=op.y && y<op.y+op.h;
  let clip = null;
  let pixel;
  for (const op of ops) {
    if (op.type==='clip') clip = op;
    else if (op.type==='unclip') clip = null;
    else if (op.type==='bg') pixel = op.top;
    else if (op.type==='rect') {
      if ((!clip || inBox(clip)) && inBox(op)) pixel = op.color;
    } else assert.fail('Unexpected '+op.type);
  }
  assert.equal(clip,null);
  return pixel.slice(0,3);
}

test('each wipe keeps both scenes and their foreground bands under complementary clips',t=>{
  const s = pair(t,'presentation={wipe({direction:R.getInputProps().direction})}');
  for (const direction of ['from-left','from-right','from-top','from-bottom']) {
    for (const f of [8,9,10,11,12]) {
      const ops = s.renderSceneIR(f,'Scene',{direction}).ops;
      for (const x of [0,19,20,39,40,59,60,79]) for (const y of [0,10,13,24,25,38,49]) {
        const distance = {'from-left':(x+0.5)/80,'from-right':(79.5-x)/80,
          'from-top':(y+0.5)/50,'from-bottom':(49.5-y)/50}[direction];
        const incoming = distance<(f-8)/4;
        const v = y>=10 && y<25 ? 119 : 136;
        assert.deepEqual(sample(ops,x,y),incoming?[0,v,0]:[v,0,0],direction+' '+[f,x,y]);
      }
    }
  }
});

test('a fade can fade out the previous scene and keep distinct presentation styles',t=>{
  const s = pair(t,'presentation={fade({shouldFadeOutExitingScene:true,enterStyle:{opacity:0.25}})}');
  const ops = s.renderSceneIR(10,'Scene').ops.filter(o=>o.type==='rect');
  assert.deepEqual(ops.map(o=>o.color[3]),[128,128,64,64]);
});

test('missing presentation uses a slide from the left',t=>{
  const ops = pair(t,'').renderSceneIR(10,'Scene').ops;
  assert.deepEqual(sample(ops,5,15),[0,119,0]);
  assert.deepEqual(sample(ops,75,15),[119,0,0]);
});

test('invalid transition durations, offsets and neighboring connectors reject clearly',t=>{
  const seq='<S.Sequence durationInFrames={6}><div/></S.Sequence>';
  const tr='<S.Transition timing={linearTiming({durationInFrames:4})}/>';
  const overlay='<S.Overlay durationInFrames={4}><div/></S.Overlay>';
  for (const [jsx,error] of [
    [seq+tr+tr+seq,/follow|consecutive/i], [seq+tr+overlay+seq,/follow|consecutive/i],
    [seq+overlay+overlay+seq,/follow|consecutive/i],[overlay+seq,/Overlay/],[seq+overlay,/Overlay/],
    [seq+tr.replace('{durationInFrames:4}','{durationInFrames:7}')+seq,/duration|short/i],
    [seq.replace('durationInFrames','loop durationInFrames'),/loop/],
    [seq.replace('durationInFrames','offset={0.5} durationInFrames'),/offset/],
    [seq+overlay.replace('{4}','{14}')+seq,/Overlay/],
  ]) {
    const s = project(t,'const Scene=()=> <S>'+jsx+'</S>;');
    assert.throws(()=>s.renderSceneIR(0,'Scene'),error,jsx);
  }
});
