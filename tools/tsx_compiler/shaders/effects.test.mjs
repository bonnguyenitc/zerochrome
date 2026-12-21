import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import {createRequire} from 'node:module';
import os from 'node:os';
import path from 'node:path';
import {after,test} from 'node:test';
import {Internals} from 'remotion';
import {createSession} from '../src/compiler.mjs';
import {previewDefaults} from '../preview/render.mjs';
import {createPainter} from '../preview/paint.mjs';
import {canvasBinding} from '../preview/binding.mjs';
import {effectModule} from './effects.mjs';
import {releaseShader} from './webgl.mjs';

const require=createRequire(import.meta.url);
const manifest=require('@remotion/effects/package.json');
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'zc-effects-'));
after(()=>{
  releaseShader();
  fs.rmSync(dir,{recursive:true,force:true});
});
const w=96,h=64;
function fixture(code) {
  const entry=path.join(dir,'Effects.tsx');
  fs.writeFileSync(entry,`import React from 'react';
    import {Composition,AbsoluteFill,HtmlInCanvas,Solid,Img,CanvasImage,AnimatedImage,useCurrentFrame} from 'remotion';
    ${code}
    export const Root=()=> <Composition id="Demo" component={Scene} width={96} height={64} fps={24} durationInFrames={24}/>;`);
  const session=createSession(entry,{...previewDefaults(),cacheDir:dir});
  const paint=createPainter(w,h);
  const ir=(input={},frame=0,inlinePlanes=true)=>session.renderSceneIR(frame,'Demo',input,{inlinePlanes});
  const pixels=(...args)=>Buffer.from(paint(ir(...args)).data());
  return {ir,pixels};
}
const at=(bytes,x,y)=>[...bytes.subarray((w*y+x)*4,(w*y+x+1)*4)];
const digest=bytes=>createHash('sha256').update(bytes).digest('hex');

// Supply required options and move neutral effects away from their defaults.
// Red and green are exchanged by the 2×2×2 LUT.
const options={
  blur:{"radius":4},
  lut:{"content":"LUT_3D_SIZE 2\n0 0 0\n0 1 0\n1 0 0\n1 1 0\n0 0 1\n0 1 1\n1 0 1\n1 1 1\n"},
  noiseDisplacement:{"center":[0.5,0.5],"radius":0.4},
  regionBlur:{"topLeft":[0,0],"bottomRight":[0.8,0.7]},
  scale:{"scale":0.8},
  starburst:{"rays":8,"colors":["#201daa","#ffee33"]},
  tint:{"color":"#1234ff"},
  xyTranslate:{"x":6},
  uvTranslate:{"u":0.25},
  invert:{"amount":1},
  brightness:{"amount":0.18},
  contrast:{"amount":1.45},
  saturation:{"amount":0.4},
  colorKey:{"keyColor":"#223344"},
  colorCorrection:{"exposure":0.45},
  contourLines:{"spacing":9,"scale":30,"lineWidth":2,"offsetX":3,"opacity":1},
  curves:{"points":[[0,0],[0.5,0.7],[1,1]]},
  exposure:{"stops":0.55},
  filmBurn:{"progress":0.4},
  cornerPin:{"topLeft":[0.2,0.18]},
  hue:{"degrees":70},
  irisWipe:{"outerRadius":27},
  levels:{"gamma":1.6},
  radialWipe:{"progress":0.42},
  shadowsHighlights:{"shadows":0.4,"highlights":-0.2},
  vibrance:{"amount":0.7},
  whiteBalance:{"temperature":0.4},
};

test('all public effect subpaths draw distinct TSX pixels in either seek order',()=>{
  assert.equal(manifest.version,require('../package.json').dependencies.remotion);
  const cases=[];
  const imports=[];
  for (const key of Object.keys(manifest.exports).filter(s=>/^\.\/[a-z0-9-]+$/.test(s))) {
    const slug=key.slice(2);
    const names=slug==='translate'?['xyTranslate','uvTranslate']:[slug.replace(/-([a-z])/g,(_,c)=>c.toUpperCase())];
    imports.push('import {'+names.join(',')+'} from "@remotion/effects/'+slug+'";');
    cases.push(...names);
  }
  assert.equal(imports.length,91);
  assert.equal(cases.length,92);
  const {ir}=fixture(imports.join('\n')+`
    const options=${JSON.stringify(options)};
    const effects={${cases.join(',')}};
    const Scene=({name})=><HtmlInCanvas width={96} height={64} effects={name?[effects[name](options[name]||{})]:[]}>
      <div style={{position:'absolute',top:3,left:2,width:80,height:55,backgroundColor:'#223344'}}/>
      <div style={{position:'absolute',top:7,left:12,width:38,height:25,backgroundColor:'#ef3355'}}/>
    </HtmlInCanvas>;`);
  const raw=name=>ir({name}).ops.find(op=>op.pixels).pixels;
  const unchanged=digest(raw(null));
  const hashes=new Map();
  const document=globalThis.document;
  for (const name of cases) {
    const out=raw(name);
    assert.equal(out.byteLength,w*h*4,name);
    const hash=digest(out);
    assert.notEqual(hash,unchanged,name+' ignored');
    hashes.set(name,hash);
    assert.equal(globalThis.document,document,name+' leaked a canvas factory');
  }
  assert.equal(new Set(hashes.values()).size,cases.length);
  for (const name of cases.reverse()) assert.equal(digest(raw(name)),hashes.get(name),name);
});

test('ordered passes, disabled effects, UV coordinates and intermediate sizes preserve alpha',()=>{
  const {ir,pixels}=fixture(`
    import {invert} from '@remotion/effects/invert';
    import {xyTranslate} from '@remotion/effects/translate';
    import {lut} from '@remotion/effects/lut';
    const Scene=({disabled,reverse,half})=>{
      const tint=lut(${JSON.stringify(options.lut)});
      const invertRgb=invert({amount:1,disabled});
      const shift=xyTranslate({x:8,y:6});
      return <HtmlInCanvas width={96} height={64} effectsOutputSize={half?{width:48,height:32}:undefined}
        effects={reverse?[tint,shift]:[invertRgb,shift,tint]}>
        <div style={{position:'absolute',left:4,top:6,width:20,height:18,backgroundColor:'#102040'}}/>
      </HtmlInCanvas>;
    };`);
  const bytes=ir().ops.find(op=>op.pixels).pixels;
  assert.deepEqual(at(bytes,13,13),[223,239,191,255]);
  assert.deepEqual(at(bytes,6,9),[0,0,0,0]);
  assert.deepEqual(at(bytes,12,11),[0,0,0,0]);
  assert.deepEqual(at(pixels({disabled:true}),13,13),[32,16,64,255]);
  assert.deepEqual(pixels({disabled:true}),pixels({reverse:true}));
  assert.deepEqual(at(pixels({half:true}),25,23),[223,239,191,255]);
  assert.deepEqual(pixels(),pixels({},0,false));
});

test('images, video, a shape and a Solid use the same effect on the correct local frame',()=>{
  const src=canvasBinding().createCanvas(w,h);
  const ctx=src.getContext('2d');
  for (let i=0;i<2;i++) {
    ctx.fillStyle=i===0?'#102040':'#ef3355';
    ctx.fillRect(0,0,w,h);
    fs.writeFileSync(path.join(dir,'frame'+i+'.png'),src.toBuffer('image/png'));
  }
  const convert=(...args)=>execFileSync('ffmpeg',['-nostdin','-v','error','-framerate','24','-i','frame%d.png',...args],{cwd:dir});
  convert('-c:v','ffv1','-pix_fmt','bgr0','clip.mkv');
  convert('-plays','1','-f','apng','clip.apng');
  const {pixels}=fixture(`
    import {invert} from '@remotion/effects/invert';
    import {Video} from '@remotion/media';
    import {Rect} from '@remotion/shapes';
    const effects=[invert({amount:1})];
    const Scene=({type})=>{
      if(type==='image')return <Img src="frame0.png" effects={effects}/>;
      if(type==='canvas')return <CanvasImage src="frame0.png" effects={effects}/>;
      if(type==='video')return <Video src="clip.mkv" effects={effects} muted/>;
      if(type==='animation')return <AnimatedImage src="clip.apng" effects={effects}/>;
      if(type==='shape')return <Rect width={96} height={64} fill="#102040" effects={effects}/>;
      return <Solid width={96} height={64} color="#102040" effects={effects}/>;
    };`);
  for (const type of ['image','canvas','video','animation','shape','solid']) {
    assert.deepEqual(at(pixels({type}),10,9),[239,223,191,255],type);
  }
  for (const type of ['video','animation']) {
    assert.deepEqual(at(pixels({type},1),10,9),[16,204,170,255],type);
  }
});

test('a presentation effect processes the blended frame once, including the single-sided holds',()=>{
  const {pixels}=fixture(`
    import {TransitionSeries as T,linearTiming} from '@remotion/transitions';
    import {linearBlur} from '@remotion/transitions/linear-blur';
    import {invert} from '@remotion/effects/invert';
    const Scene=()=> <T>
      <T.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#ff0000'}}/></T.Sequence>
      <T.Transition timing={linearTiming({durationInFrames:8})} presentation={linearBlur({effects:[invert()]})}/>
      <T.Sequence durationInFrames={12}><AbsoluteFill style={{backgroundColor:'#00ff00'}}/></T.Sequence>
    </T>;`);
  assert.deepEqual(at(pixels({},0),40,30),[0,255,255,255]);
  const mid=at(pixels({},8),40,30);
  assert.ok(mid.every((v,i)=>Math.abs(v-[128,128,255,255][i])<=1),String(mid));
  assert.deepEqual(at(pixels({},14),40,30),[255,0,255,255]);
});

test('the root package and subpaths expose options, schemas and upstream validation',()=>{
  const root=effectModule('@remotion/effects');
  assert.equal(typeof root.checkerboard,'function');
  assert.equal(root.starburstEffectSchema.rays.min,2);
  assert.throws(()=>effectModule('@remotion/effects/blur').blur({radius:NaN}),/radius/);
  assert.throws(()=>effectModule('@remotion/effects/absent'),/Unsupported effect module/);
  assert.throws(()=>effectModule('@remotion/effects/blur/preview'),/Unsupported effect module/);
});

test('a padded magnifier keeps its origin at the content corner and restores the chain reader',()=>{
  const {pixels}=fixture(`
    import {magnify} from '@remotion/effects/magnify';
    const Scene=({pad})=><HtmlInCanvas width={56} height={40} growBounds={pad}
      style={{position:'absolute',left:18,top:12}}
      effects={[magnify({center:[0,0],magnification:200,size:22,feather:0})]}>
      <AbsoluteFill style={{backgroundColor:'#112334'}}/>
      <div style={{position:'absolute',top:0,left:0,width:7,height:7,backgroundColor:'#cc2030'}}/>
    </HtmlInCanvas>;`);
  const reader=Internals.getEffectChainLink;
  const baseline=pixels({pad:0});
  assert.deepEqual(at(baseline,28,21),[204,32,48,255]);
  for (const pad of [8,12,0]) {
    const padded=pixels({pad});
    assert.equal(Internals.getEffectChainLink,reader);
    for (let y=14;y<48;y++) for(let x=20;x<72;x++) {
      assert.deepEqual(at(padded,x,y),at(baseline,x,y),'pad '+pad+' at '+x+','+y);
    }
  }
});
