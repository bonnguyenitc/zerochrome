import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {cube} from '@remotion/transitions/cube';
import {flip} from '@remotion/transitions/flip';
import {createSession} from '../src/compiler.mjs';
import {faceTransform,projectPixels,projectLayers} from '../src/project.mjs';
import {createFontRegistry} from '../src/ttf_metrics.mjs';
import {previewDefaults} from './render.mjs';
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
          presentation={(getInputProps().cube ? cube : flip)({direction:'from-left',perspective:160,...getInputProps().styles})}/>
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
  function rgb(styles,step=2,x=48) {
    const data=paint(session.renderSceneIR(4+step,'Plane',{styles},{inlinePlanes:true})).data();
    return [...data.slice((32*width+x)*4,(32*width+x)*4+3)];
  }
  assert.deepEqual(rgb({innerEnterStyle:{transform:'scale(1)'}}),[0,204,0]);
  assert.deepEqual(rgb({innerExitStyle:{transform:'none'}},4),[204,0,0]);
  assert.deepEqual(rgb({innerEnterStyle:{backfaceVisibility:'visible'}}),[0,204,0]);
  assert.deepEqual(rgb({innerExitStyle:{transformOrigin:'left center'}},2,2),[204,0,0]);
  assert.deepEqual(rgb({outerEnterStyle:{perspective:'800px'}},6),[0,204,0]);
  assert.deepEqual(rgb({outerExitStyle:{perspective:'none'}}),[204,0,0]);
  assert.throws(()=>rgb({outerExitStyle:{perspective:'80rem'}}),/Perspective/);
});

test('projected text loads local font paths even when native declarations use WSL paths',t=>{
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'zc-host-font-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const font = createFontRegistry(previewDefaults()).sans;
  if (!font) return t.skip('no TrueType font available');
  // A backslash is a legal POSIX filename character. Force different paths
  // even when running this Windows path translation check on macOS or Linux.
  const file=path.join(dir,process.platform==='win32' ? 'host.ttf' : 'win\\host.ttf');
  fs.copyFileSync(font.path,file);
  const fonts=createFontRegistry({wslPaths:true,fonts:{sans:file}});
  assert.notEqual(fonts.declarations()[0].path,fonts.declarations({host:true})[0].path);
  const ops=[{type:'ttftext',fontId:0,text:'Fit',x:10,y:10,sizePx:24,align:0,color:[255,255,255,255]}];
  const assets={projectedImage:(w,h,pixels)=>({pixels})};
  projectLayers(ops,0,{kind:'flip',direction:'from-left',entering:false,perspective:200,progress:0.1},
    box,{width,height,source:{width,height},frame:1,fonts,assets});
  assert.ok(ops[0].pixels.some(n=>n>0));
});

test('face textures stay local when moved offscreen, clipped by a parent, or scaled',t=>{
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'zc-parent-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const file=path.join(dir,'Parent.tsx');
  fs.writeFileSync(file,`import React from 'react';
    import {Composition,AbsoluteFill,getInputProps} from 'remotion';
    import {TransitionSeries as S,linearTiming} from '@remotion/transitions';
    import {flip} from '@remotion/transitions/flip';
    const Scene=()=>{
      const {left=0,clip=false,scale=1,w=96,h=64,perspective=100,direction='from-left',innerExitStyle}=getInputProps();
      return <div style={{position:'absolute',width:clip?34:96,height:64,overflow:clip?'hidden':'visible'}}>
        <div style={{position:'absolute',left,top:0,width:w,height:h,transform:'scale('+scale+')',transformOrigin:'left top'}}>
          <S>
            <S.Sequence durationInFrames={12}>
              <AbsoluteFill style={{overflow:'hidden'}}>
                <AbsoluteFill style={{backgroundColor:'#ff0000'}} />
                <div style={{position:'absolute',right:0,top:0,width:'25%',height:'100%',backgroundColor:'#00ff00'}}/>
              </AbsoluteFill>
            </S.Sequence>
            <S.Transition timing={linearTiming({durationInFrames:8})} presentation={flip({direction,perspective,innerExitStyle})}/>
            <S.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#ffffff'}}/></S.Sequence>
          </S>
        </div>
      </div>;
    };
    export const Root=()=> <Composition id="Parent" component={Scene} width={96} height={64} fps={30} durationInFrames={16}/>;`);
  const session=createSession(file,{ttf:false,cacheDir:path.join(dir,'cache')});
  const paint=createPainter(width,height);
  const frame=props=>Buffer.from(paint(session.renderSceneIR(7,'Parent',props,{inlinePlanes:true})).data());
  const row=(image,y,x,len)=>image.subarray((y*width+x)*4,(y*width+x+len)*4);
  const full=frame({});
  const relative=frame({innerExitStyle:{position:'relative',left:8,top:5}});
  assert.deepEqual(relative,frame({left:8,innerExitStyle:{position:'relative',top:5}}));
  assert.deepEqual(row(relative,37,8,88),row(full,32,0,88));
  const shifted=frame({left:-24});
  const clipped=frame({left:-24,clip:true});
  let green=0,hidden=0;
  for(let y=0;y<height;y++){
    assert.deepEqual(row(shifted,y,0,72),row(full,y,24,72));
    assert.deepEqual(row(clipped,y,0,34),row(shifted,y,0,34));
    for(let x=0;x<width;x++){
      if(x<34 && row(clipped,y,x,1)[1]===255) green++;
      if(x>=34){
        assert.deepEqual([...row(clipped,y,x,1)],[0,0,0,255]);
        if(row(shifted,y,x,1)[1]>0) hidden++;
      }
    }
  }
  assert.ok(green>0 && hidden>0,'visible and hidden stripe pixels '+[green,hidden]);
  for (const direction of ['from-left','from-top']) {
    const scaled=frame({scale:0.5,direction});
    const small=frame({w:48,h:32,perspective:50,direction});
    for(let i=0;i<scaled.length;i+=4) {
      assert.equal(scaled[i]+scaled[i+1]>0,small[i]+small[i+1]>0,'perspective at '+[direction,i/4]);
    }
  }
  assert.throws(()=>frame({w:8192,h:8192}),/16 megapixels/);
});
