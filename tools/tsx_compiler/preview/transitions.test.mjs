// Execute the upstream canvas presenter and ZeroChrome on the same Skia
// surface. The inputs share colors and dimensions, no layout or clip code.
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createCanvas,Path2D} from '@napi-rs/canvas';
import {clockWipe} from '@remotion/transitions/clock-wipe';
import {iris} from '@remotion/transitions/iris';
import {fade} from '@remotion/transitions/fade';
import {slide} from '@remotion/transitions/slide';
import {wipe} from '@remotion/transitions/wipe';
import {pushCut} from '@remotion/transitions/push-cut';
import {createSession} from '../src/compiler.mjs';
import {createPainter} from './paint.mjs';
import {shaderAvailable} from '../shaders/webgl.mjs';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const width = 128, height = 72;
const cardinal = ['from-left','from-top','from-right','from-bottom'];
const allDirections = [...cardinal,'from-top-left','from-bottom-left','from-top-right','from-bottom-right'];
const cases = [
  ['fade',fade,{}],
  ['iris',iris,{width,height}],
  ['clockWipe',clockWipe,{width,height}],
  ['pushCut',pushCut,{}],
  ['pushCut',pushCut,{cutProgress:0.625,flashFrames:3,flashColor:'#2266ff',flashOpacity:0.6}],
  ['pushCut',pushCut,{cutProgress:0.5,flashFrames:0,flashOpacity:0.8}],
  // At 3/8 the outgoing flash has already started. Zero flashFrames
  // suppresses only its incoming tail. Translucency tests both layers.
  ['pushCut',pushCut,{flashFrames:0},'#1ce8bb80'],
  ...cardinal.map(direction=>['slide',slide,{direction}]),
  ...allDirections.map(direction=>['wipe',wipe,{direction}]),
];

function background(color) {
  const canvas = createCanvas(width,height);
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = color;
  ctx.fillRect(0,0,width,height);
  return canvas;
}

const nextImage = background('#db142d');
const prevImage = background('#1ce8bb');

test('pushCut scales positioned artwork on both sides of the edit',async t=>{
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'zc-push-cut-'));
  t.after(()=>fs.rmSync(dir,{force:true,recursive:true}));
  const props = {cutProgress:0.5,outgoingScale:2,incomingStartScale:2,incomingEndScale:1,flashOpacity:0};
  const file = path.join(dir,'Cut.tsx');
  fs.writeFileSync(file,`import React from 'react';
    import {Composition,AbsoluteFill} from 'remotion';
    import {TransitionSeries as S,linearTiming} from '@remotion/transitions';
    import {pushCut} from '@remotion/transitions/push-cut';
    const Art=({left})=> <AbsoluteFill style={{backgroundColor:'#000'}}>
      <div style={{position:'absolute',left,top:20,width:32,height:32,backgroundColor:'#fff'}}/>
    </AbsoluteFill>;
    const Scene=()=> <S>
      <S.Sequence durationInFrames={12}><Art left={32}/></S.Sequence>
      <S.Transition timing={linearTiming({durationInFrames:8})} presentation={pushCut(${JSON.stringify(props)})}/>
      <S.Sequence durationInFrames={12}><Art left={64}/></S.Sequence>
    </S>;
    export const Root=()=> <Composition id="Cut" component={Scene} width={128} height={72} fps={30} durationInFrames={16}/>;`);
  function art(left) {
    const canvas = background('black');
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = 'white';
    ctx.fillRect(left,20,32,32);
    return canvas;
  }
  const session = createSession(file,{ttf:false,cacheDir:path.join(dir,'cache')});
  const paint = createPainter(width,height);
  const ref = createCanvas(width,height);
  const presenter = pushCut(props).canvas(ref);
  const images = {nextImage:art(32),prevImage:art(64)};
  for (let i=0;i<=8;i++) {
    presenter.draw({...images,width,height,pixelRatio:1,time:i/8,presentationDurationInFrames:8,passedProps:props});
    const expected = ref.data();
    const actual = paint(await session.renderSceneIRAsync(i+4,'Cut')).data();
    // Both edges land on integer coordinates. Threshold the upstream
    // texture filtering at half coverage to compare the complete footprint.
    for (let j=0;j<expected.length;j+=4) {
      assert.equal(actual[j]>=128,expected[j]>=128,'step '+i+' at '+[j/4%width,Math.floor(j/4/width)]);
    }
  }
});
for (const [name,factory,props,incoming] of cases) {
  test('Remotion canvas comparison for '+name+' '+(props.direction ?? JSON.stringify(props)),async t=>{
    const dir = fs.mkdtempSync(path.join(os.tmpdir(),'zc-canvas-'));
    t.after(()=>fs.rmSync(dir,{force:true,recursive:true}));
    const file = path.join(dir,'Transition.tsx');
    const radial = name==='iris' || name==='clockWipe';
    if (radial) {
      const old = Object.getOwnPropertyDescriptor(globalThis,'Path2D');
      Object.defineProperty(globalThis,'Path2D',{value:Path2D,configurable:true});
      t.after(()=>{
        if (old) Object.defineProperty(globalThis,'Path2D',old);
        else delete globalThis.Path2D;
      });
    }
    fs.writeFileSync(file,`import React from 'react';
      import {Composition,AbsoluteFill} from 'remotion';
      import {TransitionSeries as S,linearTiming} from '@remotion/transitions';
      import {${name}} from '@remotion/transitions/${name.replace(/[A-Z]/g,c=>'-'+c.toLowerCase())}';
      const Scene=()=> <S>
        <S.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#db142d'}}/></S.Sequence>
        <S.Transition timing={linearTiming({durationInFrames:8})} presentation={${name}(${JSON.stringify(props)})}/>
        <S.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'${incoming ?? '#1ce8bb'}'}}/></S.Sequence>
      </S>;
      export const Root=()=> <Composition id="Test" component={Scene} width={${width}} height={${height}} fps={30} durationInFrames={16}/>;`);
    const session = createSession(file,{cacheDir:path.join(dir,'cache'),ttf:false});
    const paint = createPainter(width,height);
    const canvas = createCanvas(width,height);
    const upstream = factory(props);
    const presenter = upstream.canvas(canvas);
    const enterImage = incoming ? background(incoming) : prevImage;
    for (let step=0;step<=8;step++) {
      // The outgoing sequence has unmounted on the first post-transition frame.
      const params = {width,height,time:step/8,pixelRatio:1,presentationDurationInFrames:8,
        passedProps:upstream.props,prevImage:enterImage,nextImage:incoming && step===8 ? null : nextImage};
      // Radial presentations leave the exiting scene underneath. Sample
      // coverage without it so the opaque background cannot hide edge alpha.
      let coverage;
      if (radial) {
        presenter.draw({...params,nextImage:null});
        coverage = Buffer.from(canvas.data());
      }
      presenter.draw(params);
      if (incoming) {
        // The IR has an opaque black composition background, including after
        // the outgoing layer disappears. Composite the reference on it too.
        const ctx = canvas.getContext('2d');
        ctx.save();
        ctx.globalCompositeOperation = 'destination-over';
        ctx.fillStyle = '#000';
        ctx.fillRect(0,0,width,height);
        ctx.restore();
      }
      const expected = canvas.data();
      const actual = paint(await session.renderSceneIRAsync(4+step,'Test')).data();
      let checked = 0;
      for (let i=0;i<expected.length;i+=4) {
        // Canvas antialiases the shared boundary. The native DSL samples the
        // center of each pixel. Only fractional coverage may be excluded.
        if (name==='wipe' && expected[i+3]!==255) continue;
        if (radial && coverage[i+3]!==0 && coverage[i+3]!==255) continue;
        for (let c=0;c<4;c++) {
          if (Math.abs(actual[i+c]-expected[i+c])>2) {
            assert.fail('step '+step+', pixel '+[i/4%width,Math.floor(i/4/width)]+
              ' got '+actual.slice(i,i+4).join(',')+', expected '+expected.slice(i,i+4).join(','));
          }
        }
        checked++;
      }
      assert.ok(checked>=width*height*0.97,'too few fully covered pixels');
    }
  });
}

// The core and Skia test suites stay usable without the optional native
// WebGL package. Its own npm test always requires a working installation.
if (shaderAvailable()) await import('../shaders/transitions.test.mjs');
