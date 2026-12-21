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
import {createSession} from '../src/compiler.mjs';
import {createPainter} from './paint.mjs';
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
for (const [name,factory,props] of cases) {
  test('Remotion canvas comparison for '+name+' '+(props.direction ?? ''),async t=>{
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
      import {${name}} from '@remotion/transitions/${name==='clockWipe'?'clock-wipe':name}';
      const Scene=()=> <S>
        <S.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#db142d'}}/></S.Sequence>
        <S.Transition timing={linearTiming({durationInFrames:8})} presentation={${name}(${JSON.stringify(props)})}/>
        <S.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#1ce8bb'}}/></S.Sequence>
      </S>;
      export const Root=()=> <Composition id="Test" component={Scene} width={${width}} height={${height}} fps={30} durationInFrames={16}/>;`);
    const session = createSession(file,{cacheDir:path.join(dir,'cache'),ttf:false});
    const paint = createPainter(width,height);
    const canvas = createCanvas(width,height);
    const upstream = factory(props);
    const presenter = upstream.canvas(canvas);
    for (let step=0;step<=8;step++) {
      const params = {width,height,time:step/8,pixelRatio:1,passedProps:upstream.props,prevImage,nextImage};
      // Radial presentations leave the exiting scene underneath. Sample
      // coverage without it so the opaque background cannot hide edge alpha.
      let coverage;
      if (radial) {
        presenter.draw({...params,nextImage:null});
        coverage = Buffer.from(canvas.data());
      }
      presenter.draw(params);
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
