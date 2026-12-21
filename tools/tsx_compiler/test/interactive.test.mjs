import assert from 'node:assert/strict';
import {test} from 'node:test';
import fs from 'node:fs';
import os from 'node:os';
import {createRequire} from 'node:module';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createSession} from '../src/compiler.mjs';
import {resolveStyle} from '../src/style.mjs';
import {createRuntime,discoverCompositions,renderCompositionTree} from '../src/runtime.mjs';

const require=createRequire(import.meta.url);
const React=require('react');
const {renderToStaticMarkup}=require('react-dom/server');
const R=require('remotion');
const {VideoContext}=require(path.join(path.dirname(require.resolve('remotion')),'use-video.js'));
const video={id:'Scene',width:240,height:120,fps:30,durationInFrames:16};
function reference(frame, children) {
  const {Internals:I}=R;
  const h=React.createElement;
  return renderToStaticMarkup(h(I.RemotionEnvironmentContext.Provider,
    {value:{isRendering:true,isStudio:false,isPlayer:false}},
    h(I.CanUseRemotionHooksProvider,null,h(VideoContext.Provider,{value:video},
      h(I.TimelineContext.Provider,{value:{frame:{Scene:frame}}},children)))));
}
function tree(React,R,record,tag,props,options) {
  const h=React.createElement;
  const Probe=props=>{
    const {width,height,durationInFrames}=R.useVideoConfig();
    record([R.useCurrentFrame(),durationInFrames,width,height,props.a??null,props.width,
      props.height,props.style?.opacity,R.useIsInsideNonPremountFreeze()]);
    return null;
  };
  if (tag==='create') return h(R.Interactive.create({Component:Probe,...options}),props);
  return h(tag==='fill'?R.AbsoluteFill:R.Interactive[tag],props,h(Probe,{}));
}
const modes=[
 ['fill',{from:3,durationInFrames:5}],
 ['Div',{from:2,trimBefore:3,playbackRate:1.5,durationInFrames:8}],
 ['create',{from:3,durationInFrames:5,width:32,height:15,a:2,style:{opacity:0.8}},{layout:'absolute-fill'}],
 ['create',{width:50,height:3,hidden:false,a:3}],
 ['Div',{from:-2,freeze:1,durationInFrames:9}],
 ['Span',{from:2,durationInFrames:3,loop:true}],
 ['Svg',{from:1,durationInFrames:5}],
 ['fill',{durationInFrames:3,hidden:true}],
 ['fill',{from:13,freeze:40}],
 ['Div',{from:-2,freeze:2,trimBefore:2,playbackRate:2}],
 ['Div',{from:-1,freeze:1,playbackRate:f=>f<2?1.5:0.75}],
 ['Span',{from:3,trimBefore:7,freeze:3}],
 ['Div',{from:3,durationInFrames:4,freeze:3,loop:true}],
 ['P',{from:9}],
 ['Div',{from:-2,durationInFrames:5,playbackRate:1.25,trimBefore:2}],
 ['Div',{from:-2,durationInFrames:5,playbackRate:2,loop:true,trimBefore:1}],
 ['Section',{from:2,durationInFrames:6,loop:true,loopBehavior:'extend',playbackRate:f=>f<4?1.5:0.75}],
 ['Button',{from:1,trimBefore:3,durationInFrames:5,playbackRate:0.75}],
];

test('timed layers match Remotion hooks on all 288 frames including negative starts and clipped freezes',()=>{
  const runtime=createRuntime();
  for (const [tag,props,options] of modes) {
    for (let frame=0;frame<video.durationInFrames;frame++) {
      const expected=[],actual=[];
      reference(frame,tree(React,R,x=>expected.push(x),tag,props,options));
      const component=()=>tree(runtime.React,runtime.Remotion,x=>actual.push(x),tag,props,options);
      renderCompositionTree(runtime,{...video,component},frame,{});
      assert.deepEqual(actual,expected,tag+' frame '+frame+' '+JSON.stringify(props));
    }
  }
});

test('each Interactive element produces the same HTML or SVG tag and respects its active window',()=>{
  const rt=createRuntime();
  const h=rt.React.createElement;
  const api=rt.Remotion.Interactive;
  const tags=Object.keys(R.Interactive).filter(name=>/^[A-Z]/.test(name));
  assert.equal(tags.length,35);
  assert.deepEqual(Object.keys(api).sort(),Object.keys(R.Interactive).sort());
  for (const tag of tags) {
    const props={from:2,durationInFrames:3,'data-sample':'test'};
    const ref=reference(2,React.createElement(R.Interactive[tag],props));
    const component=()=>h(api[tag],props);
    const nodes=f=>renderCompositionTree(rt,{...video,component},f,{}).nodes;
    assert.equal(nodes(1).length,0,tag);
    assert.equal(nodes(5).length,0,tag);
    const [node]=nodes(2);
    assert.equal(node.tag,ref.match(/^<([a-z0-9]+)/)[1],tag);
    assert.equal(node.props['data-sample'],'test',tag);
    assert.equal('durationInFrames' in node.props,false);
  }
});

test('Interactive.create forwards only child props to an absolute-fill component and preserves output sizing',()=>{
  const rt=createRuntime();
  const {React:{createElement:h},Remotion:{Interactive}}=rt;
  let observed;
  const Block=Interactive.create({layout:'absolute-fill',Component:props=>{observed=props;return h('div',null)}});
  const component=()=>h(Block,{width:48,height:30,style:{opacity:0.75},from:1,label:'A',controls:{}});
  const [node]=renderCompositionTree(rt,{...video,component},1,{}).nodes;
  assert.deepEqual(observed,{label:'A'});
  assert.equal(node.props.style.width,48);
  assert.equal(node.props.style.height,30);
  assert.equal(node.props.style.opacity,0.75);
  assert.equal(node.props.style.overflow,'hidden');
});

test('legacy schema wrapping preserves props without adding a sequence, unless opted in',()=>{
  const rt=createRuntime();
  const {Interactive,useCurrentFrame}=rt.Remotion;
  const Component=({from,controls})=>rt.React.createElement('div',{from,controls,frame:useCurrentFrame()});
  for(const wrapInSequence of [false,true]){
    const Block=Interactive.withSchema({Component,schema:{},componentName:'Block',wrapInSequence});
    const component=()=>rt.React.createElement(Block,{from:2,controls:{name:'Demo'}});
    const [node]=renderCompositionTree(rt,{...video,component},3,{}).nodes;
    assert.equal(node.props.from,wrapInSequence?undefined:2);
    assert.equal(node.props.frame,wrapInSequence?1:3);
    assert.equal(node.props.controls,wrapInSequence?undefined:null);
  }
  assert.throws(()=>Interactive.create({}),/Component/);
  assert.throws(()=>Interactive.create({Component,layout:'grid'}),/layout/);
});

function project(t,code) {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'zc-interactive-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const file=path.join(dir,'Layer.tsx');
  fs.writeFileSync(file,`import React from 'react';
    import {AbsoluteFill,Composition,Img,Interactive as I,Sequence,useCurrentFrame} from 'remotion';
    ${code}
    export const Root=()=> <Composition {...${JSON.stringify(video)}} component={Scene}/>;`);
  return createSession(file,{ttf:false,cacheDir:path.join(dir,'cache')});
}

test('an offset SVG and custom layer honor nested timing and produce the intended geometry',t=>{
  const s=project(t,`
    const Bar=I.create({Component:({width})=><I.Div style={{position:'absolute',width:width+useCurrentFrame(),height:6,backgroundColor:'#7a1e34'}}/>});
    const Scene=()=> <AbsoluteFill from={3} durationInFrames={5}>
      <I.Svg width={40} height={22} viewBox="0 0 40 22" from={1}>
        <I.G fill="#0d2e73"><I.Rect x={2} y={3} width={26} height={14} durationInFrames={1}/></I.G>
      </I.Svg>
      <Bar from={2} width={13}/>
    </AbsoluteFill>;`);
  const byRed=(f,r)=>s.renderSceneIR(f,'Scene').ops.filter(op=>op.color?.[0]===r);
  assert.equal(byRed(3,13).length,0);
  assert.deepEqual(byRed(4,13).map(o=>[o.x,o.y,o.w,o.h]),[[2,3,26,14]]);
  assert.equal(byRed(5,13).length,0);
  assert.equal(byRed(4,122).length,0);
  assert.equal(byRed(7,122)[0].w,15);
  assert.equal(byRed(8,122).length,0);
});

test('individual CSS transforms precede transform in a fixed order and handle percentage units',t=>{
  const individual={transform:'translate(3px, 4px)',scale:'200% 150%',rotate:'0.25turn',translate:'28px 10%'};
  const combined={transform:'translate(28px, 10%) rotate(90deg) scale(2, 1.5) translate(3px, 4px)'};
  assert.deepEqual(resolveStyle({style:individual}).transform,resolveStyle({style:combined}).transform);
  const s=project(t,`
    const Scene=props=><I.Div style={{width:24,height:18,backgroundColor:'#2994be',
      position:'absolute',top:45,left:37,transformOrigin:'left center',...props}}/>;`);
  const rect=props=>s.renderSceneIR(2,'Scene',props).ops.find(o=>o.color?.[0]===41);
  assert.deepEqual(rect(individual),rect(combined));
  assert.notDeepEqual(rect(individual),rect({}));
  assert.equal(resolveStyle({style:{scale:0}}).transform[0].x,0);
  assert.equal(resolveStyle({style:{translate:'none'}}).transform,undefined);
  assert.equal(resolveStyle({style:{rotate:'z 100grad'}}).transform[0].deg,90);
  assert.equal(resolveStyle({style:{translate:'-35% 5px'}}).transform[0].x.value,-35);
  assert.equal(resolveStyle({style:{scale:'2px'}}).transform,undefined);
});

test('Sequence defaults to a row, AbsoluteFill to a column, and explicit styles take precedence',t=>{
  const s=project(t,`
    const Scene=({mode,style})=>{
      const Tag=mode==='fill'?AbsoluteFill:Sequence;
      return <Tag width={100} height={50} style={style}>
        <div style={{width:20,height:12,backgroundColor:'#0f1234'}}/>
        <div style={{width:22,height:15,backgroundColor:'#e83c22'}}/>
      </Tag>;
    };`);
  const pos=props=>{
    const rect=s.renderSceneIR(0,'Scene',props).ops.find(op=>op.color?.[0]===232);
    return [rect.x,rect.y];
  };
  assert.deepEqual(pos({}),[20,0]);
  assert.deepEqual(pos({mode:'fill'}),[0,12]);
  assert.deepEqual(pos({style:{flexDirection:'column'}}),[0,12]);
  const invalid=project(t,'const Scene=()=> <Sequence layout="none" cropLeft={0.2}/>;');
  assert.throws(()=>invalid.renderSceneIR(0,'Scene'),/absolute-fill/);
});

test('AbsoluteFill keeps compositions discoverable outside a running timeline',()=>{
  const rt=createRuntime(), h=rt.React.createElement;
  const {AbsoluteFill,Folder,Composition,Still}=rt.Remotion;
  const root=()=>h(AbsoluteFill,null,h(Folder,{name:'Films'},
    h(AbsoluteFill,null,h(Composition,{...video,component:()=>null})),
    h(Still,{id:'Photo',width:100,height:50,component:()=>null})));
  assert.deepEqual(discoverCompositions(rt,root).map(c=>[c.id,c.folder]),[['Scene','Films'],['Photo','Films']]);
});

test('CSS insets obey the cascade, shorthand and proportional limits',()=>{
  const className='[clip-path:inset(0%_50%_0%_25%)]';
  assert.deepEqual(resolveStyle({className}).insetCrop,{top:0,right:0.5,bottom:0,left:0.25});
  assert.equal(resolveStyle({className,style:{clipPath:'none'}}).insetCrop,null);
  const crop=clipPath=>resolveStyle({style:{clipPath}}).insetCrop;
  assert.deepEqual(crop('inset(110% 0% 0% 0%)'),{top:1,right:0,bottom:0,left:0});
  assert.deepEqual(crop('inset(60% 80% 140% 20%)'),{top:0.3,right:0.8,bottom:0.7,left:0.2});
  assert.deepEqual(crop('inset(10% 0 25%)'),{top:0.1,right:0,bottom:0.25,left:0});
});

test('nested folders expose the same names as Remotion during discovery and rendering',()=>{
  const rt=createRuntime();
  const expected=[],actual=[],frames=[];
  function root(react,remotion,record,register) {
    const h=react.createElement;
    const {Folder,FolderContext,Composition,Still}=remotion;
    const Leaf=({id})=>{
      const current=react.useContext(FolderContext);
      record.push(current);
      if (!register) return null;
      const component=()=>{frames.push(react.useContext(FolderContext));return null};
      return h(id==='Short'?Still:Composition,{...video,id,component});
    };
    return h(react.Fragment,null,
      h(Folder,{name:'Films'},h(Folder,{name:'India'},h(Folder,{name:'Goa'},h(Leaf,{id:'Cala'}))),
        h(FolderContext.Consumer,null,v=>h(Leaf,{id:v.folderName}))),
      h(FolderContext.Provider,{value:{parentName:'Exports',folderName:'Social'}},h(Leaf,{id:'Short'})),
      h(Leaf,{id:'Root'}));
  }
  renderToStaticMarkup(root(React,R,expected,false));
  const comps=discoverCompositions(rt,root(rt.React,rt.Remotion,actual,true));
  assert.deepEqual(actual,expected);
  assert.deepEqual(comps.map(c=>[c.id,c.folder]),[['Cala','Films/India/Goa'],['Films','Films'],['Short','Exports/Social'],['Root','']]);
  for (const comp of comps) renderCompositionTree(rt,comp,0,{});
  assert.deepEqual(frames,expected);
  assert.throws(()=>discoverCompositions(rt,rt.React.createElement(rt.Remotion.Folder,{name:''})),/Folder/);
  assert.equal(rt.state.registryMode,false);
});

test('prefetch matches the upstream render branch and leaves URL queries and encoded hashes alone',async()=>{
  const prefetch=createRuntime().Remotion.prefetch;
  const original=Object.getOwnPropertyDescriptor(globalThis,'window');
  try {
    globalThis.window={process:{env:{NODE_ENV:'test'}}};
    assert.equal(R.getRemotionEnvironment().isRendering,true);
    for(const src of ['file:///movie%23a.mp4?query=3#t=1,2','audio.wav#one#two','frame.png','data:,image%23']) {
      const reference=R.prefetch(src);
      const actual=prefetch(src,{onProgress:()=>assert.fail('rendering must not start a fetch')});
      actual.free();
      actual.free();
      assert.equal(await actual.waitUntilDone(),await reference.waitUntilDone());
      reference.free();
    }
  } finally {
    if (original) Object.defineProperty(globalThis,'window',original);
    else delete globalThis.window;
  }
});

test('Player unblock handles are idempotent and have no effect on the render barrier or a later frame',()=>{
  const rt=createRuntime();
  const s=rt.Remotion;
  assert.throws(()=>s.useBufferState(),/hook call/);
  const handles=[];
  const component=()=>{
    const {delayPlayback}=s.useBufferState();
    const render=s.delayRender('frame');
    const first=delayPlayback();
    const second=delayPlayback();
    first.unblock();
    first.unblock();
    assert.equal(rt.state.playbackBlocks.size,1);
    assert.equal(rt.state.delays.has(render),true);
    s.continueRender(render);
    handles.push(second);
    const watcher=s.watchStaticFile('sound.wav',()=>assert.fail('Studio callback'));
    watcher.cancel();
    watcher.cancel();
    return null;
  };
  const result=renderCompositionTree(rt,{...video,component},0,{});
  assert.match(result.warnings.join(' '),/only available.*Studio/);
  renderCompositionTree(rt,{...video,component},1,{});
  handles[0].unblock();
  assert.equal(rt.state.playbackBlocks.size,1);
  handles[1].unblock();
  assert.equal(rt.state.playbackBlocks.size,0);
});

test('schemas, interpolation validators, playback errors and retired primitives follow the installed API',()=>{
  const s=createRuntime().Remotion;
  for (const key of ['assertValidInterpolateEasingOption','assertValidInterpolatePosterizeOption','MediaPlaybackError','absoluteFillSchema']) {
    assert.equal(s[key],R[key],key);
  }
  assert.throws(()=>s.assertValidInterpolateEasingOption([v=>v],3),/one entry per segment/);
  assert.throws(()=>s.assertValidInterpolatePosterizeOption(0),/positive finite/);
  const err=new s.MediaPlaybackError({src:'intro.mp4',message:'missing source'});
  assert.equal(err.name,'MediaPlaybackError');
  assert.equal(err.src,'intro.mp4');
  assert.equal(s.Experimental.useIsPlayer(),false);
  assert.throws(()=>s.Experimental.Clipper(),/removed/);
  assert.throws(()=>s.Experimental.Null(),/removed/);
});

test('Img timing skips missing sources in hidden windows and honors the width and height attributes',t=>{
  const image=fileURLToPath(new URL('../../../examples/assets/logo.ppm',import.meta.url));
  const s=project(t,`
    const Scene=()=> <AbsoluteFill>
      <Img src="missing.ppm" hidden/>
      <Img width={32} height={20} src={${JSON.stringify(image)}} from={3} durationInFrames={2}/>
    </AbsoluteFill>;`);
  const frames=[2,3,4,5].map(f=>s.renderSceneIR(f,'Scene'));
  for (const frame of frames) assert.deepEqual(frame.warnings,[]);
  assert.deepEqual(frames.map(ir=>ir.ops.filter(op=>op.type==='img').map(o=>[o.w,o.h])),
    [[],[[32,20]],[[32,20]],[]]);
});

// A fixed seed makes every counterexample reproducible by its scene number.
// Sample a fractional clock, a speed ramp or a repeat at both levels. Some
// scenes freeze either level or add an explicit Freeze or transparent fill.
test('nested timing and visibility match 48,000 server-rendered Remotion frames',()=>{
  let seed=52541;
  const rand=()=>((seed=(seed*1664525+1013904223)>>>0)/4294967296);
  const pick=items=>items[Math.floor(rand()*items.length)];
  const choose=()=>{
    const props={
      from:pick([-3,-1,0,1,3,5]),
      durationInFrames:pick([3,5,9,13]),
      playbackRate:pick([1,0.125,0.1,0.33,1.5,2.4,0.75,1/3,2/3,0.05,3,3.2,
        f=>f<2?1.5:0.75,f=>0.2+(f%7)*0.23,f=>f<3?2:1]),
      trimBefore:pick([0,0,2,3]),
    };
    if (rand()<0.5) {
      props.loop=true;
      props.loopBehavior=pick(['extend','repeat']);
    }
    if (rand()<0.3) props.freeze=pick([0,1,3,6,10,20]);
    return props;
  };
  const rt=createRuntime();
  for (let i=0;i<3000;i++) {
    const outer=choose(),inner=choose();
    const freeze=rand()<0.14?pick([0,3,7,29]):null;
    const extra=rand()<0.3;
    function scene({createElement:h},api,results) {
      const Child=()=>{
        const cfg=api.useVideoConfig();
        results.push([api.useCurrentFrame(),cfg.width,cfg.height,cfg.durationInFrames,api.useIsInsideNonPremountFreeze()]);
        return null;
      };
      let node=h(Child);
      if (freeze!==null) node=h(api.Freeze,{frame:freeze},node);
      node=h(api.Interactive.Div,inner,node);
      if (extra) node=h(api.AbsoluteFill,null,node);
      return h(api.AbsoluteFill,outer,node);
    }
    for (let frame=0;frame<video.durationInFrames;frame++) {
      const expected=[],actual=[];
      reference(frame,scene(React,R,expected));
      const component=()=>scene(rt.React,rt.Remotion,actual);
      renderCompositionTree(rt,{...video,component},frame,{});
      const label='scene '+i+', frame '+frame;
      assert.equal(actual.length,expected.length,label);
      if (!expected.length) continue;
      assert.deepEqual(actual[0].slice(1),expected[0].slice(1),label);
      assert.ok(Math.abs(actual[0][0]-expected[0][0])<1e-8,label+' expected '+expected[0][0]+', received '+actual[0][0]);
    }
  }
});
