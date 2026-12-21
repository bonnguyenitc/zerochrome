import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {after,test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {createSession} from '../src/compiler.mjs';
import {createPainter} from '../preview/paint.mjs';
import {previewDefaults} from '../preview/render.mjs';
import {releaseShader} from './webgl.mjs';

const width=96, height=64, bytes=width*height*4;
const cases = [
  ['blur-slide','blurSlide',{direction:'from-top',blur:0.5}],
  ['book-flip','bookFlip',{direction:'from-bottom'}],
  ['cross-zoom','crossZoom',{strength:0.35}],
  ['crosswarp','crosswarp',{}],
  ['dissolve','dissolve',{lineWidth:0.07,spreadColor:'#bb6622',hotColor:'#ffeebb',pow:2,intensity:0.6}],
  ['dreamy-zoom','dreamyZoom',{rotation:9,scale:1.4}],
  ['film-burn','filmBurn',{seed:3}],
  ['linear-blur','linearBlur',{intensity:0.08}],
  ['ripple','ripple',{amplitude:50,speed:20}],
  ['swap','swap',{reflection:0.15,perspective:0.3,depth:3}],
  ['zoom-blur','zoomBlur',{rotation:0.75}],
  ['zoom-in-out','zoomInOut',{}],
];
const imports = cases.map(([id,name])=>'import {'+name+'} from "@remotion/transitions/'+id+'";').join('\n');

const dir = fs.mkdtempSync(path.join(os.tmpdir(),'zc-shaders-'));
after(()=>{
  releaseShader();
  fs.rmSync(dir,{recursive:true,force:true});
});

function setup(body,w=width,h=height) {
  const entry = path.join(dir,'Shader.tsx');
  fs.writeFileSync(entry,`import React from 'react';
    import {Composition,AbsoluteFill,Artifact,useCurrentFrame} from 'remotion';
    import {TransitionSeries as T,linearTiming,useTransitionProgress} from '@remotion/transitions';
    ${imports}
    const timing=linearTiming({durationInFrames:8});
    const first=<T.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#193f84'}}>
      <div style={{position:'absolute',left:0,top:0,width:32,height:40,backgroundColor:'#e7c45b'}}/>
    </AbsoluteFill></T.Sequence>;
    const second=<T.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#c33751'}}>
      <div style={{position:'absolute',left:48,top:16,width:48,height:48,backgroundColor:'#62d9b7'}}/>
    </AbsoluteFill></T.Sequence>;
    const effects=[${cases.map(([,name,props])=>name+'('+JSON.stringify(props)+')').join(',')}];
    ${body}
    export const Root=()=> <Composition id="Test" width={${w}} height={${h}} fps={24}
      durationInFrames={24} component={Scene}/>;`);
  const session = createSession(entry,{...previewDefaults(),cacheDir:dir});
  const paint = createPainter(w,h);
  const ir = (frame,input={},inlinePlanes=true)=>session.renderSceneIR(frame,'Test',input,{inlinePlanes});
  const pixels = (...args)=>Buffer.from(paint(ir(...args)).data());
  return {session,paint,ir,pixels,entry};
}

const scene = `const Scene=({index=0})=><T>{first}<T.Transition timing={timing} presentation={effects[index]}/>{second}</T>;`;
const sample = (pixels,x,y,w=width)=>[...pixels.subarray(4*(y*w+x),4*(y*w+x)+4)];

test('all twelve presentations match independent full-frame Remotion WebGL draws and seeks',async t=>{
  const frames = [4,6,8,10,12,7,10];
  const reference = execFileSync(process.execPath,[fileURLToPath(new URL('./reference.mjs',import.meta.url))],{
    input:JSON.stringify({width,height,cases,frames}),maxBuffer:4*1024*1024,
  });
  assert.equal(reference.length,bytes*frames.length*cases.length);
  const {pixels}=setup(scene);
  for (const [index,[id]] of cases.entries()) {
    await t.test(id,()=>{
      for (const [j,frame] of frames.entries()) {
        const offset = (index*frames.length+j)*bytes;
        const expected = reference.subarray(offset,offset+bytes);
        const actual = pixels(frame,{index});
        const mismatch = actual.findIndex((value,i)=>value!==expected[i]);
        if (mismatch>=0) {
          const x = (mismatch>>2)%width, y = Math.floor(mismatch/(width*4));
          assert.fail(id+' frame '+frame+' at '+x+','+y+': got '+sample(actual,x,y)+' expected '+sample(expected,x,y));
        }
      }
    });
  }
});

test('native QOI assets and inline preview pixels agree across effect and size changes',()=>{
  const {pixels,ir}=setup(scene);
  for (const index of [0,3,11,0]) {
    const op=ir(7,{index},false).ops.find(op=>op.type==='img');
    assert.ok(fs.existsSync(op.path) && op.path.endsWith('.qoi'));
    assert.deepEqual(pixels(7,{index}),pixels(7,{index},false));
  }
  const inset=setup(`const Scene=()=> <AbsoluteFill style={{backgroundColor:'#204060'}}>
    <div style={{position:'absolute',left:12,top:8,width:48,height:32,overflow:'hidden'}}>
      <T style={{width:96,height:64,transform:'scale(0.5)',transformOrigin:'top left'}}>
        {first}<T.Transition timing={timing} presentation={crosswarp()}/>{second}
      </T>
    </div></AbsoluteFill>;`);
  const frame=inset.pixels(8);
  assert.deepEqual(sample(frame,11,10),[32,64,96,255]);
  assert.deepEqual(sample(frame,60,38),[32,64,96,255]);
  assert.notDeepEqual(sample(frame,20,24),[32,64,96,255]);
  assert.deepEqual(frame,inset.pixels(8,{},false));
  const small=setup(scene,48,32);
  assert.equal(small.pixels(8).length,48*32*4);
  assert.deepEqual(pixels(7),pixels(7,{},false));
});

test('alpha is premultiplied through the shader and the parent clip and opacity apply once',()=>{
  const {ir,pixels}=setup(`const Scene=()=> <AbsoluteFill style={{backgroundColor:'#0000ff'}}>
    <div style={{position:'absolute',left:8,top:4,width:64,height:40,overflow:'hidden',opacity:0.5}}>
      <T style={{width:96,height:64}}>
        <T.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'rgba(200,60,0,0.5)'}}/></T.Sequence>
        <T.Transition presentation={linearBlur({intensity:0.1})} timing={timing}/>
        <T.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'rgba(200,60,0,0.5)'}}/></T.Sequence>
      </T>
    </div>
  </AbsoluteFill>;`);
  const op=ir(8).ops.find(o=>o.type==='img');
  assert.equal(op.alpha,128);
  const close=(actual,expected)=>assert.ok(actual.every((v,i)=>Math.abs(v-expected[i])<=1),actual+' vs '+expected);
  close(sample(op.pixels,15,15),[200,60,0,128]);
  const frame=pixels(8);
  close(sample(frame,18,24),[50,15,191,255]);
  assert.deepEqual(sample(frame,74,24),[0,0,255,255]);
  assert.deepEqual(frame,pixels(8,{},false));
});

test('overlapping transitions retain both local clocks, sidecars and nested composites',()=>{
  const {ir,pixels}=setup(`const Panel=({name,color})=>{
    const {entering,exiting}=useTransitionProgress();
    return <AbsoluteFill style={{backgroundColor:color}}>
      <Artifact filename={name+'.txt'} content={[useCurrentFrame(),entering,exiting].join('/')}/>
    </AbsoluteFill>;
  };
  const Scene=()=> <T>
    <T.Sequence durationInFrames={12}><Panel name="one" color="#ff0000"/></T.Sequence>
    <T.Transition timing={timing} presentation={linearBlur()}/>
    <T.Sequence durationInFrames={8}><Panel name="two" color="#00ff00"/></T.Sequence>
    <T.Transition timing={timing} presentation={zoomBlur()}/>
    <T.Sequence durationInFrames={12}><Panel name="three" color="#0000ff"/></T.Sequence>
  </T>;`);
  assert.deepEqual(ir(8).artifacts.map(a=>[a.filename,a.content]),[
    ['one.txt','8/1/0.5'],['two.txt','4/0.5/0.5'],['three.txt','4/0.5/0'],
  ]);
  assert.deepEqual(ir(4).artifacts.map(a=>a.content),['4/1/0','0/0/0','0/0/0']);
  const point=sample(pixels(8),48,32);
  assert.ok(point.every((v,i)=>Math.abs(v-[64,64,128,255][i])<=1),String(point));
  assert.deepEqual(pixels(8),pixels(8,{},false));
  assert.deepEqual(sample(pixels(12),48,32),[0,0,255,255]);
});

test('changing props, a missing side and a gap do not reuse stale pixels',()=>{
  const {pixels}=setup(`const Scene=({seed=1,hidden=false,offset=0})=> <T>
    {first}<T.Transition timing={timing} presentation={filmBurn({seed})}/>
    <T.Sequence durationInFrames={12} hidden={hidden} offset={offset}>
      <AbsoluteFill style={{backgroundColor:'#00ff00'}}/>
    </T.Sequence>
  </T>;`);
  const a=pixels(7);
  assert.notDeepEqual(a,pixels(7,{seed:12}));
  assert.deepEqual(a,pixels(7));
  assert.deepEqual(pixels(7,{hidden:true}),pixels(1));
  assert.deepEqual(pixels(7,{offset:8}),pixels(1));
  assert.deepEqual(sample(pixels(13,{offset:8}),48,32),[0,255,0,255]);
});

test('missing optional dependencies and unsupported custom chains have specific diagnostics',()=>{
  const {entry,ir}=setup(`const Scene=({chain=false})=> <T>
    {first}<T.Transition timing={timing} presentation={crosswarp(chain?{effects:[{}]}:{})}/>{second}
  </T>;`);
  assert.throws(()=>ir(8,{chain:true}),/custom transition effect chains/);
  const check=`import {createSession} from './src/compiler.mjs';
    try {
      createSession(process.argv[1],{ttf:false}).renderSceneIR(8,'Test');
      process.exitCode=1;
    } catch(e) {console.log(e.message)}`;
  const message=execFileSync(process.execPath,['--no-addons','--input-type=module','-e',check,entry],
    {cwd:fileURLToPath(new URL('../',import.meta.url)),encoding:'utf8'});
  assert.match(message,/crosswarp requires CPU WebGL2/);
  assert.match(message,/npm ci --prefix tools\/tsx_compiler\/shaders/);
});
