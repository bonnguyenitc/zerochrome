import assert from 'node:assert/strict';
import {test} from 'node:test';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {createSession} from '../src/compiler.mjs';
import {previewDefaults} from './render.mjs';
import {createPainter} from './paint.mjs';
import {shaderAvailable} from '../shaders/webgl.mjs';
import {effectPackage} from '../shaders/effects.mjs';

function fixture(t,code) {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'zc-canvas-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const entry=path.join(dir,'Layer.tsx');
  fs.writeFileSync(entry,`import React from 'react';
    import * as R from 'remotion';
    const {AbsoluteFill,HtmlInCanvas,Solid,createEffect,createEffectImplementation}=R;
    ${code}
    export const Root=()=> <R.Composition id="Layer" component={Scene} width={96} height={64} fps={24} durationInFrames={12}/>;`);
  const session=createSession(entry,{...previewDefaults(),cacheDir:dir});
  const paint=createPainter(96,64);
  const ir=(frame=0,input={},inlinePlanes=true)=>session.renderSceneIR(frame,'Layer',input,{inlinePlanes});
  const pixels=(...args)=>Buffer.from(paint(ir(...args)).data());
  return {ir,pixels};
}
const at=(data,x,y)=>[...data.slice((y*96+x)*4,(y*96+x)*4+4)];

test('captures flow in flex rows and size their contents independently of display size',t=>{
  const {ir,pixels}=fixture(t,`
    const Scene=()=> <AbsoluteFill style={{flexDirection:'row'}}>
      <HtmlInCanvas width={24} height={32} style={{width:48,height:64}}
        onPaint={({element,canvas})=>{
          if(element.clientWidth!==24||element.clientHeight!==32||canvas.width!==24||canvas.height!==32)
            throw new Error('logical capture size changed');
          canvas.getContext('2d').drawElementImage(element,0,0);
        }}>
        <Solid width={24} height={32} color="#d74563"/>
      </HtmlInCanvas>
      <HtmlInCanvas width={48} height={64}>
        <AbsoluteFill style={{backgroundColor:'#198569'}}/>
      </HtmlInCanvas>
    </AbsoluteFill>;`);
  const layers=ir().ops.filter(op=>op.type==='img');
  assert.deepEqual(layers.map(o=>[o.x,o.y,o.w,o.h]),[[0,0,48,64],[48,0,48,64]]);
  const frame=pixels();
  assert.deepEqual(at(frame,45,59),[215,69,99,255]);
  assert.deepEqual(at(frame,50,6),[25,133,105,255]);
});

test('Interactive crop follows a forwarded style, keeps the surrounding layer visible and observes timing',t=>{
  const {pixels}=fixture(t,`
    const Box=R.Interactive.create({Component:({style})=>
      <R.Interactive.Div style={{...style,width:64,height:48,backgroundColor:'#46bb71'}}>A</R.Interactive.Div>});
    const Scene=()=> <AbsoluteFill style={{backgroundColor:'#05315e'}}>
      <Box from={2} durationInFrames={3} cropLeft={0.5} cropBottom={0.25}/>
    </AbsoluteFill>;`);
  assert.deepEqual(at(pixels(1),48,21),[5,49,94,255]);
  const frame=pixels(2);
  assert.deepEqual(at(frame,31,21),[5,49,94,255]);
  assert.deepEqual(at(frame,32,21),[70,187,113,255]);
  assert.deepEqual(at(frame,50,36),[5,49,94,255]);
  assert.deepEqual(at(pixels(5),48,21),[5,49,94,255]);
});

test('CSS insets use native clips under rotation and reflection and restore the parent',t=>{
  const {ir,pixels}=fixture(t,`
    const Scene=({outer,inner,clipPath})=><AbsoluteFill style={{backgroundColor:'#05315e'}}>
      <AbsoluteFill style={{transform:outer}}>
        <R.Interactive.Div style={{width:96,height:64,rotate:inner,clipPath,backgroundColor:'#46bb71'}}/>
      </AbsoluteFill>
      <div style={{position:'absolute',width:8,height:8,backgroundColor:'#eeeeee'}}/>
    </AbsoluteFill>;`);
  const base=[5,49,94,255], green=[70,187,113,255];
  for (const opts of [{inner:'45deg'},{outer:'rotate(45deg)'},{outer:'scaleX(-1)'}]) {
    const input={...opts,clipPath:'inset(0 0 0 50%)'};
    const frame=pixels(0,input), mirrored=opts.outer==='scaleX(-1)';
    assert.deepEqual(at(frame,60,32),mirrored?base:green);
    assert.deepEqual(at(frame,36,32),mirrored?green:base);
    assert.deepEqual(at(frame,4,4),[238,238,238,255]);
    assert.ok(!ir(0,input).ops.some(op=>op.type==='img'));
  }
  assert.deepEqual(at(pixels(0,{clipPath:'inset(110% 0% 0% 0%)'}),60,32),base);
});

test('drawing a source rectangle at a destination point keeps its size',t=>{
  const {pixels}=fixture(t,`
    const Scene=()=> <HtmlInCanvas width={96} height={64}
      onPaint={({elementImage,canvas})=>{
        canvas.getContext('2d').drawElementImage(elementImage,8,4,10,6,40,24);
      }}>
      <Solid width={96} height={64} color="#2c7fa5"/>
    </HtmlInCanvas>;`);
  const frame=pixels();
  assert.deepEqual(at(frame,40,24),[44,127,165,255]);
  assert.deepEqual(at(frame,49,29),[44,127,165,255]);
  assert.deepEqual(at(frame,50,29),[0,0,0,255]);
  assert.deepEqual(at(frame,49,30),[0,0,0,255]);
});

test('a disabled chain preserves overflowing children of a zero-height parent',t=>{
  const {pixels}=fixture(t,`
    const ignored=createEffect({type:'test.ignore',label:'Ignore',backend:'2d',schema:{},
      calculateKey:()=>'',validateParams:()=>{},setup:()=>{},cleanup:()=>{},apply:()=>{}});
    const Scene=()=> <div style={{height:0}} effects={[ignored({disabled:true})]}>
      <div style={{position:'absolute',width:28,height:22,backgroundColor:'#c70d8a'}}/>
    </div>;`);
  assert.deepEqual(at(pixels(),18,13),[199,13,138,255]);
});

test('a cropped first layer keeps its own background inside the crop',t=>{
  const {ir,pixels}=fixture(t,`
    const Scene=()=> <AbsoluteFill cropLeft={0.5} style={{backgroundColor:'#df515f'}}/>;`);
  assert.deepEqual(ir().ops[0].top,[0,0,0]);
  const frame=pixels();
  assert.deepEqual(at(frame,18,21),[0,0,0,255]);
  assert.deepEqual(at(frame,65,21),[223,81,95,255]);
});

test('a paint callback cannot move or clip the output crop',t=>{
  const {pixels}=fixture(t,`
    const Scene=()=> <HtmlInCanvas width={96} height={64} cropRight={0.25} cropTop={0.5}
      onPaint={({canvas,element})=>{
        const ctx=canvas.getContext('2d');
        ctx.drawElementImage(element,0,0);
        ctx.translate(240,180);
        ctx.rect(0,0,1,1);
        ctx.clip();
      }}>
      <Solid width={96} height={64} color="#ef510f"/>
    </HtmlInCanvas>;`);
  const frame=pixels();
  assert.deepEqual(at(frame,35,31),[0,0,0,255]);
  assert.deepEqual(at(frame,71,32),[239,81,15,255]);
  assert.deepEqual(at(frame,72,47),[0,0,0,255]);
});

test('custom paint precedes custom 2D effects, obeys local clocks and cleans up after every frame',t=>{
  const {ir,pixels}=fixture(t,`
    let live=0,painted=false;
    const addBlock=createEffect({
      type:'test.block',label:'Block',schema:{},calculateKey:({color})=>color,
      validateParams:props=>{if(!props.color)throw new Error('color required')},
      implementations:{'2d':createEffectImplementation({
        setup:target=>{
          if(live!==0||!painted)throw new Error('incorrect lifecycle');
          live++;
          return target.getContext('2d');
        },
        apply:({state,source,params,width,height,outputWidth,outputHeight,contentRect})=>{
          if(width!==96||height!==64||outputWidth!==96||outputHeight!==64||contentRect.width!==96)throw new Error('dimensions');
          state.drawImage(source,0,0);
          state.fillStyle=params.color;
          state.fillRect(20,20,12,12);
        },
        cleanup:()=>{live--;painted=false},
      })},
    });
    const Child=()=> <Solid width={48} height={32} color={R.useCurrentFrame()===0?'#f70340':'#4422aa'}/>;
    const Scene=()=> <HtmlInCanvas width={48} height={32} from={2} durationInFrames={4}
      style={{position:'absolute',left:12,top:10}} pixelDensity={2} effects={[addBlock({color:'#10af42'})]}
      onInit={()=>{if(live)throw new Error('leaked init');live++;return ()=>live--}}
      onPaint={({canvas,elementImage,element,pixelDensity})=>{
        if(live!==1 || canvas.width!==96 || pixelDensity!==2 || element.clientWidth!==48)throw new Error('paint setup');
        const ctx=canvas.getContext('2d');
        ctx.drawElementImage(elementImage,0,0);
        ctx.fillStyle='#193552';
        ctx.fillRect(2,2,12,12);
        painted=true;
      }}>
      <Child/>
    </HtmlInCanvas>;`);
  assert.deepEqual(ir(1).ops.map(o=>o.type),['bg']);
  const frame=pixels(2);
  assert.deepEqual(at(frame,15,13),[25,53,82,255]);
  assert.deepEqual(at(frame,24,22),[16,175,66,255]);
  assert.deepEqual(at(frame,45,22),[247,3,64,255]);
  assert.deepEqual(at(pixels(3),45,22),[68,34,170,255]);
  assert.deepEqual(frame,pixels(2,{},false));
  assert.deepEqual(ir(6).ops.map(o=>o.type),['bg']);
});

test('growBounds makes room around the content without moving it, and crop preserves transparency',t=>{
  const {ir,pixels}=fixture(t,`
    const expand=createEffect({type:'test.expand',label:'Expand',backend:'2d',schema:{},
      calculateKey:()=>'',validateParams:()=>{},setup:t=>t.getContext('2d'),cleanup:()=>{},
      apply:({state,source,contentRect,width,height,outputWidth,outputHeight})=>{
        if(width!==24||height!==16||contentRect.x!==4||contentRect.y!==4||contentRect.width!==16||
          contentRect.height!==8||outputWidth!==48||outputHeight!==32) throw new Error('wrong bounds');
        state.fillStyle='#204060';
        state.fillRect(0,0,width,height);
        state.drawImage(source,0,0);
      }});
    const Scene=()=> <HtmlInCanvas width={32} height={16} growBounds={8} style={{position:'absolute',left:20,top:18}}
      effectsOutputSize={{width:16,height:8}} effects={[expand()]}>
      <Solid width={32} height={16} color="#abc123" cropLeft={0.5}/>
    </HtmlInCanvas>;`);
  const op=ir().ops.find(o=>o.type==='img');
  assert.deepEqual([op.x,op.y,op.w,op.h],[12,10,48,32]);
  const data=pixels();
  assert.deepEqual(at(data,10,20),[0,0,0,255]);
  assert.deepEqual(at(data,15,12),[32,64,96,255]);
  assert.deepEqual(at(data,27,22),[32,64,96,255]);
  assert.deepEqual(at(data,43,22),[171,193,35,255]);
});

test('browser probes stay accurate, disabled effects skip setup and invalid input fails early',t=>{
  const {ir}=fixture(t,`
    const Scene=({mode})=>{
      if(R.isHtmlInCanvasSupported() || HtmlInCanvas.isSupported() || HtmlInCanvas.isNestingSupported() ||
        !R.getHtmlInCanvasUnsupportedMessage().includes(R.HTML_IN_CANVAS_UNSUPPORTED_MESSAGE))throw new Error('browser probe');
      const fail=()=>{throw new Error('never run')};
      const effect=createEffect({type:'custom',label:'custom',backend:'webgpu',schema:{},setup:fail,
        apply:fail,cleanup:fail,validateParams:()=>{},calculateKey:()=>''});
      return <HtmlInCanvas width={48} height={24} effects={[effect({disabled:mode!=='gpu'})]}
        growBounds={mode==='bounds'?-1:0} pixelDensity={mode==='density'?0:1}
        cropTop={mode==='crop'?1.1:0} effectsOutputSize={mode==='large'?{width:8192,height:8192}:undefined}
        onInit={mode==='init'?()=>undefined:undefined} onPaint={mode==='async'?async()=>{}:undefined}>
        <AbsoluteFill style={{backgroundColor:'#112233'}}/>
      </HtmlInCanvas>;
    };`);
  assert.equal(ir().ops.at(-1).type,'img');
  for (const [mode,error] of [['gpu',/backend/],['bounds',/growBounds/],['density',/pixelDensity/],
    ['crop',/crop/],['large',/megapixels/],['init',/cleanup/],['async',/synchronous/]]) {
    assert.throws(()=>ir(0,{mode}),error);
  }
});

if (shaderAvailable() && effectPackage()) await import('../shaders/effects.test.mjs');
