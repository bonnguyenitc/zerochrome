import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {cube} from '@remotion/transitions/cube';
import {flip} from '@remotion/transitions/flip';
import {createSession} from '../src/compiler.mjs';
import {faceTransform,projectPixels} from '../src/project.mjs';
import {createPainter} from './paint.mjs';

const width=96, height=64;
const box={x:0,y:0,w:width,h:height};
const directions=['from-left','from-right','from-top','from-bottom'];

// Record the actual uniforms submitted by Remotion. This tests the facing,
// clock, hinge and perspective independently of our inverse sampler, without
// pretending to have a GPU or comparing against a second copy of our code.
function capture(factory,props) {
  const state = {};
  const draws = [];
  const put = (name,...values)=>{state[name]=values;};
  const gl = new Proxy({
    createProgram:()=>({}),createShader:()=>({}),
    getShaderParameter:()=>true,getProgramParameter:()=>true,
    getUniformLocation:(_,key)=>key,
    uniform2f:put,uniform1i:put,uniform1f:put,
    texImage2D:(...args)=>{state.image=args.at(-1);},
    drawArrays:()=>draws.push({...state}),
  },{get:(target,key)=>target[key] ?? (()=>{})});
  const presentation = factory(props);
  const render = presentation.canvas({getContext:()=>gl});
  return time=>{
    draws.length=0;
    render.draw({nextImage:'old',prevImage:'new',time,width,height,pixelRatio:1,passedProps:props});
    assert.deepEqual(draws.map(d=>d.image),['old','new']);
    return draws;
  };
}

function forward(uniforms,x,y) {
  const [ox,oy]=uniforms.u_origin;
  const [cos,sin]=uniforms.u_rotation;
  const [perspective]=uniforms.u_perspective;
  const [move]=uniforms.u_translation;
  const [vertical]=uniforms.u_vertical;
  const u=x-width*ox, v=y-height*oy;
  const depth=vertical ? v*sin : -u*sin;
  const k=perspective/(perspective-depth);
  return [
    width/2 + k*((vertical ? u : cos*u+move*width)+(ox-0.5)*width),
    height/2 + k*((vertical ? cos*v+move*height : v)+(oy-0.5)*height),
  ];
}

const pixels = Buffer.alloc(width*height*4);
for (let y=0;y<height;y++) for (let x=0;x<width;x++) {
  pixels.set([2*x,3*y,47,255],4*(y*width+x));
}

for (const [kind,factory] of Object.entries({cube,flip})) {
  test(kind+' reprojects a coordinate texture against the upstream WebGL uniforms',()=>{
    let compared=0, visible=0;
    for (const direction of directions) for (const perspective of [160,1000]) {
      const reference = capture(factory,{direction,perspective});
      for (let step=0;step<=8;step++) {
        const progress = step/8;
        for (const uniforms of reference(progress)) {
          const entering = uniforms.image==='new';
          const matrix=faceTransform({kind,entering,direction,perspective,progress},box);
          const rgba=projectPixels(pixels,width,height,matrix);
          const points=[[0,0],[width,0],[width,height],[0,height]].map(([x,y])=>forward(uniforms,x,y));
          for (let y=0;y<height;y++) for (let x=0;x<width;x++) {
            const index=4*(y*width+x);
            let inside=true, edge=false;
            for (let j=0;j<4;j++) {
              const [ax,ay]=points[j], [bx,by]=points[(j+1)%4];
              const side=(bx-ax)*(y+0.5-ay)-(by-ay)*(x+0.5-ax);
              if (Math.abs(side)<1e-7) edge=true;
              if (side<0) inside=false;
            }
            if (edge) continue;
            compared++;
            if (inside!==(rgba[index+3]===255)) {
              assert.fail('coverage '+[kind,direction,perspective,progress,entering,x,y]);
            }
            if (!inside) continue;
            // Pixel values encode the source coordinates. Project them back
            // onto the destination. Allow for byte rounding and edge clamping.
            const [a,b]=forward(uniforms,rgba[index]/2+0.5,rgba[index+1]/3+0.5);
            if (Math.abs(a-x-0.5)>1 || Math.abs(b-y-0.5)>1 || rgba[index+2]!==47) {
              assert.fail('texture '+[kind,direction,perspective,progress,entering,x,y,a,b]);
            }
            visible++;
          }
        }
      }
    }
    assert.ok(compared>800000 && visible>200000);
  });
}

test('a projected edge interpolates alpha without turning a transparent pixel black',()=>{
  const source = Buffer.from([0,0,0,0,128,0,0,128,255,0,0,255,255,0,0,255]);
  const matrix = faceTransform({kind:'flip',direction:'from-left',entering:false,perspective:500,progress:0.12},
    {x:0,y:0,w:4,h:1});
  const output = projectPixels(source,4,1,matrix);
  assert.ok(output[7]>0 && output[7]<128);
  assert.deepEqual(Array.from(output.slice(4,7)),[255,0,0]);
});

test('a real TSX overlap serializes as portable images, hides back faces and keeps siblings in place',t=>{
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'zc-plane-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const file=path.join(dir,'Plane.tsx');
  fs.writeFileSync(file,`import React from 'react';
    import {Composition,AbsoluteFill,getInputProps} from 'remotion';
    import {TransitionSeries as S,linearTiming} from '@remotion/transitions';
    import {cube} from '@remotion/transitions/cube';
    import {flip} from '@remotion/transitions/flip';
    const Scene=()=> <>
      <AbsoluteFill style={{backgroundColor:'#161616'}}/>
      <S>
        <S.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#cc0000'}}/></S.Sequence>
        <S.Transition timing={linearTiming({durationInFrames:8})}
          presentation={(getInputProps().cube ? cube : flip)({direction:'from-left',perspective:160})}/>
        <S.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#00cc00'}}/></S.Sequence>
      </S>
      <div style={{position:'absolute',top:2,left:2,width:5,height:5,backgroundColor:'#0000cc'}}/>
    </>;
    export const Root=()=> <Composition id="Plane" component={Scene} width={96} height={64} fps={30} durationInFrames={16}/>;`);
  const session=createSession(file,{ttf:false,cacheDir:path.join(dir,'cache')});
  const paint=createPainter(width,height);
  const inline=session.renderSceneIR(8,'Plane',{cube:true},{inlinePlanes:true});
  const frame=Buffer.from(paint(inline).data());
  const files=()=>fs.readdirSync(path.join(dir,'cache')).filter(f=>f.endsWith('.qoi'));
  assert.equal(files().length,0);
  // A later consumer can still serialize the same IR. Decode those images
  // through the ordinary FFmpeg path and compare every output byte.
  const serialized=JSON.parse(JSON.stringify(inline));
  assert.equal(files().length,2);
  assert.deepEqual(paint(serialized).data(),frame);
  function check(step,isCube,expectedImages) {
    const ir=session.renderSceneIR(4+step,'Plane',{cube:isCube});
    const scene=session.irToRscene(ir);
    assert.doesNotMatch(scene,/NaN|Infinity/);
    assert.equal((scene.match(/^IMG /gm) || []).length,expectedImages);
    assert.deepEqual(ir.warnings,[]);
    const data=paint(ir).data();
    const rgb=(x,y)=>Array.from(data.subarray(4*(y*width+x),4*(y*width+x)+3));
    assert.deepEqual(rgb(4,4),[0,0,204]);
    return x=>rgb(x,32);
  }
  assert.deepEqual(check(0,false,0)(48),[204,0,0]);
  assert.deepEqual(check(2,false,1)(48),[204,0,0]);
  assert.deepEqual(check(4,false,0)(48),[22,22,22]);
  assert.deepEqual(check(6,false,1)(48),[0,204,0]);
  assert.deepEqual(check(8,false,0)(48),[0,204,0]);
  const mid=check(4,true,2);
  assert.deepEqual(mid(24),[0,204,0]);
  assert.deepEqual(mid(72),[204,0,0]);
});
