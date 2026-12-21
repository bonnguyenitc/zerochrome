import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {encodeQoiRgba} from '../src/assets.mjs';
import fs from 'node:fs';
import {createRequire} from 'node:module';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {createSession} from '../src/compiler.mjs';
import {maskBounds,maskPixels} from '../src/wipe_mask.mjs';
import {clipRadialLayers} from '../src/svg_clip.mjs';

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
    import {clockWipe} from '@remotion/transitions/clock-wipe';
    import {iris} from '@remotion/transitions/iris';
    import {pushCut} from '@remotion/transitions/push-cut';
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
    const {width,height,durationInFrames} = R.useVideoConfig();
    record({name,frame:R.useCurrentFrame(),width,height,durationInFrames,
      loop:R.Loop.useLoop(),...T.useTransitionProgress()});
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
    case 'terminal overlay':
      return h(S,null,seq('a',12),h(S.Overlay,{durationInFrames:6,offset:-3},h(Probe,{name:'last'})));
    case 'leading overlay':
      return h(S,null,h(S.Overlay,{durationInFrames:6,offset:3},h(Probe,{name:'first'})),seq('a',12));
    case 'track and speed':
      return h(R.Track,{from:2,durationInFrames:30},h(S,{from:1},
        seq('a',18,{playbackRate:2}),transition(4),seq('b',12,{trimBefore:2,playbackRate:f=>f<2?1:2})));
    case 'offset':
      return h(S,null,seq('a',10,{offset:2}),transition(3),seq('b',12,{offset:1}));
    case 'series and loop':
      return h(R.Series,{from:2},h(R.Series.Sequence,{durationInFrames:10,playbackRate:2},
        h(Probe,{name:'before'})),h(R.Series.Sequence,{durationInFrames:14,offset:-1},
        h(R.Loop,{durationInFrames:4,times:3,from:1,playbackRate:1.5},
          h(Probe,{name:'loop'}))),h(R.Series.Sequence,{durationInFrames:Infinity},h(Probe,{name:'tail'})));
    case 'pre-rolled infinite tail':
      return h(R.Series,null,h(R.Series.Sequence,{durationInFrames:Infinity,offset:-10},
        h(Probe,{name:'tail'})));
    case 'nested sequence':
      return h(R.Sequence,{from:1,durationInFrames:17,width:64,height:36,layout:'none'},
        h(R.Sequence,{from:2,trimBefore:1,playbackRate:2,loop:true,durationInFrames:6},
          h(Probe,{name:'nested'})),h(Probe,{name:'sibling'}));
    case 'fractional':
      return h(S,null,seq('a',9.5),transition(4),seq('b',6.25),transition(3),seq('c',12.5));
    case 'custom': {
      const component = ({children,presentationProgress,presentationDirection,
        presentationDurationInFrames,passedProps,bothEnteringAndExiting})=>{
        record({name:'custom',frame:R.useCurrentFrame(),presentationProgress,presentationDirection,
          presentationDurationInFrames,passedProps,bothEnteringAndExiting,...T.useTransitionProgress()});
        return children;
      };
      const cut = count=>h(S.Transition,{timing:T.linearTiming({durationInFrames:count}),
        presentation:{component,props:{count}}});
      return h(S,null,seq('a',10),cut(5),seq('b',8),cut(4),seq('c',11));
    }
    case 'spring':
      return h(S,null,seq('a',17),h(S.Transition,{timing:T.springTiming({durationInFrames:12,
        config:{damping:6}})}),seq('b',20));
    case 'outside':
      return h(Probe,{name:'outside'});
  }
}

for (const mode of ['overlap','edge transitions','overlay','track and speed','offset','outside',
  'series and loop','nested sequence','spring','custom','fractional','pre-rolled infinite tail',
  'terminal overlay','leading overlay']) {
  test('upstream timeline and progress match for '+mode,t=>{
    const session = project(t,`${timeline.toString()}
      const Scene=()=>timeline(React,R,T,R.getInputProps().record,${JSON.stringify(mode)});`);
    for (let frame=0;frame<video.durationInFrames;frame++) {
      const actual = [], expected = [];
      reference(frame,timeline(React,R,T,value=>expected.push(value),mode));
      session.renderSceneIR(frame,'Scene',{record:value=>actual.push(value)});
      // The reference rescales time through its parent context. Mathematically
      // identical subframes can differ by a few floating-point operations.
      assert.equal(actual.length,expected.length,'mounted children at frame '+frame);
      for (let i=0;i<actual.length;i++) {
        const {frame:local,...rest} = actual[i];
        const {frame:referenceFrame,...referenceProps} = expected[i];
        assert.ok(Math.abs(local-referenceFrame)<1e-10,
          'at frame '+frame+' got '+local+', expected '+referenceFrame);
        assert.deepEqual(rest,referenceProps,'at frame '+frame);
      }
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

test('transformOrigin resolves against the element for scales and rotations',t=>{
  const s = project(t,`const Scene=()=> <div style={{position:'absolute',left:30,top:20,width:20,height:10,
    backgroundColor:'#aa4433',transform:'scale(2)',...R.getInputProps()}}/>;`);
  const cases = [[undefined,20,15],['top left',30,20],['right bottom',10,10],
    ['bottom',20,10],['top center',20,20],['center right',10,15],['left',30,15],
    ['25% 80%',25,12],['-3px 6px',33,14],['0 0 2px',30,20],[5,25,15]];
  for (const [transformOrigin,x,y] of cases) {
    const ir = s.renderSceneIR(0,'Scene',{transformOrigin});
    const op = ir.ops.find(op=>op.type==='rect');
    assert.deepEqual([op.x,op.y,op.w,op.h],[x,y,40,20],String(transformOrigin));
  }
  const rotated = s.renderSceneIR(0,'Scene',{transform:'rotate(180deg)',transformOrigin:'left top'});
  const rect = rotated.ops.find(o=>o.type==='rect');
  assert.deepEqual([rect.x,rect.y,rect.w,rect.h],[10,10,20,10]);
  assert.match(s.renderSceneIR(0,'Scene',{transformOrigin:'left right'}).warnings.join(' '),/transformOrigin/);
});

test('pushCut applies both zoom curves around the chosen pivot and respects presentation styles',t=>{
  const s = pair(t,'presentation={pushCut({cutProgress:0.5,outgoingScale:2,incomingStartScale:2,'+
    'incomingEndScale:1,transformOrigin:"left top",flashOpacity:0,...R.getInputProps()})}');
  const bar = (f,channel,props={})=>s.renderSceneIR(f,'Scene',props).ops.find(
    op=>op.type==='rect' && op.color[channel]===119 && op.color[3]>0);
  assert.equal(bar(9,0).w,100);
  assert.equal(bar(9,1),undefined);
  assert.equal(bar(10,1).w,160);
  assert.equal(bar(10,1).x,0);
  assert.equal(bar(11,1).w,100);
  assert.equal(bar(12,1).w,80);
  assert.equal(bar(10,1,{transformOrigin:'right bottom'}).x,-80);
  assert.equal(bar(10,1,{innerEnterStyle:{transform:'scale(1.5)'}}).w,120);
  assert.equal(bar(10,1,{outerEnterStyle:{opacity:0.5}}).color[3],128);
  for (const opt of [{cutProgress:1},{flashFrames:-1},{incomingStartScale:0},{flashOpacity:2}]) {
    assert.throws(()=>s.renderSceneIR(9,'Scene',opt),/pushCut/);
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
    [seq+overlay+overlay+seq,/follow|consecutive/i],[overlay+seq,/Overlay/],
    [seq+tr.replace('{durationInFrames:4}','{durationInFrames:7}')+seq,/duration|short/i],
    [seq.replace('durationInFrames','loop durationInFrames'),/loop/],
    [seq.replace('durationInFrames','offset={0.5} durationInFrames'),/offset/],
    [seq+overlay.replace('{4}','{14}')+seq,/Overlay/],
  ]) {
    const s = project(t,'const Scene=()=> <S>'+jsx+'</S>;');
    assert.throws(()=>s.renderSceneIR(0,'Scene'),error,jsx);
  }
});

// Compare the moving edge against the real wipe canvas path for all eight
// directions. Pixel centers exactly on the antialiased edge are excluded.
function referenceWipe(direction,time) {
  const polygons = new Map();
  let points;
  const context = {
    reset(){}, save(){}, restore(){}, closePath(){}, clip(){},
    beginPath(){points=[];}, moveTo(x,y){points.push([x,y]);}, lineTo(x,y){points.push([x,y]);},
    drawImage(image){polygons.set(image,points);},
  };
  const wipe = require('@remotion/transitions/wipe').wipe({direction});
  wipe.canvas({getContext:()=>context}).draw({width:80,height:50,time,passedProps:wipe.props,
    nextImage:'out',prevImage:'in'});
  return (x,y)=>{
    const poly = polygons.get('in');
    const signed = poly.map(([ax,ay],i)=>{
      const [bx,by] = poly[(i+1)%poly.length];
      return (bx-ax)*(y+0.5-ay)-(by-ay)*(x+0.5-ax);
    });
    if (signed.some(v=>Math.abs(v)<1e-7)) return null;
    return signed.every(v=>v>0) || signed.every(v=>v<0);
  };
}

test('wipe geometry matches upstream canvas paths for all eight directions',t=>{
  const s = pair(t,'presentation={wipe({direction:R.getInputProps().direction})}');
  for (const direction of ['from-top-left','from-bottom-right','from-bottom-left','from-top-right',
    'from-left','from-right','from-top','from-bottom']) {
    for (const f of [9,10,11]) {
      const ops = s.renderSceneIR(f,'Scene',{direction}).ops;
      const incoming = referenceWipe(direction,(f-8)/4);
      for (let y=0;y<50;y++) for (let x=0;x<80;x++) {
        const inside = incoming(x,y);
        if (inside==null) continue;
        const v = y>=10 && y<25 ? 119 : 136;
        assert.deepEqual(sample(ops,x,y),inside?[0,v,0]:[v,0,0],direction+' '+[f,x,y]);
      }
    }
  }
});

test('diagonal wipes bake a single mask per picture and preserve source alpha',t=>{
  const s = project(t,`const Scene=()=> <S>
    <S.Sequence durationInFrames={12}><div/></S.Sequence>
    <S.Transition presentation={wipe({direction:'from-top-left'})} timing={linearTiming({durationInFrames:4})}/>
    <S.Sequence durationInFrames={12}>
      <R.Img src="sample.qoi" style={{width:80,height:50}}/>
    </S.Sequence>
  </S>`);
  const source = path.join(s.assets.entryDir,'sample.qoi');
  fs.writeFileSync(source,encodeQoiRgba(8,5,Buffer.alloc(8*5*4,128)));
  const frames = f=>s.renderSceneIR(f,'Scene').ops.filter(o=>o.type==='img');
  const images = frames(10);
  assert.equal(images.length,1);
  assert.notEqual(images[0].path,source);
  assert.equal(frames(10)[0].path,images[0].path);
  assert.notEqual(frames(11)[0].path,images[0].path);
  const bytes = execFileSync('ffmpeg',['-v','error','-i',images[0].path,'-pix_fmt','rgba','-f','rawvideo','-']);
  const box = images[0];
  assert.equal(bytes.length,box.w*box.h*4);
  for (let y=0;y<50;y++) for (let x=0;x<80;x++) {
    const inside = (x+0.5)/80+(y+0.5)/50<1;
    const inBox = x>=box.x && x<box.x+box.w && y>=box.y && y<box.y+box.h;
    const a = inBox ? bytes[((y-box.y)*box.w+x-box.x)*4+3] : 0;
    assert.equal(a,inside?128:0,'at '+[x,y]);
  }
});

test('a wipe clips a bare text node on either side of the cut',t=>{
  const s = project(t,`const Scene=()=> <S>
    <S.Sequence durationInFrames={12}>Before</S.Sequence>
    <S.Transition presentation={wipe()} timing={linearTiming({durationInFrames:4})}/>
    <S.Sequence durationInFrames={12}>After</S.Sequence>
  </S>`);
  const {ops} = s.renderSceneIR(10,'Scene');
  assert.deepEqual(ops.filter(o=>o.type==='clip').map(o=>[o.x+0,o.y+0,o.w,o.h]),
    [[40,0,40,50],[0,0,40,50]]);
  assert.equal(ops.filter(o=>o.type==='unclip').length,2);
});

test('sampling respects offsets, holes, scaling, rotation and rounded alpha',()=>{
  const source = Buffer.from([0,20,40,60,80,100,120,140,160].flatMap(v=>[v,0,0,240]));
  const sample = (props,bands) => {
    const box = maskBounds(bands);
    const pixels = maskPixels(props,bands,box,source,{width:3,height:3});
    return Array.from({length:box.w*box.h},(_,i)=>[pixels[i*4],pixels[i*4+3]]);
  };
  const op = {type:'img',path:'image.qoi',x:10,y:7,w:6,h:6};
  const bands = [{x:11,y:8,w:3,h:1},{x:12,y:9,w:2,h:1}];
  assert.deepEqual(sample(op,bands),[[0,240],[20,240],[20,240],[0,0],[80,240],[80,240]]);
  assert.deepEqual(sample({...op,path:'movie.ppm'},bands),[[20,240],[30,240],[40,240],[0,0],[60,240],[70,240]]);
  assert.deepEqual(sample({type:'sprite',cx:12,cy:9,scalePct:100,rotDeg:90},bands),
    [[120,240],[60,240],[0,240],[0,0],[80,240],[20,240]]);
  // The DSL rounds to -31 degrees, then video.rt takes Q8 steps of
  // (159, -96). Exact trig would incorrectly drop the upper-left sample.
  assert.deepEqual(sample({type:'sprite',cx:12,cy:9,scalePct:137,rotDeg:-31.3,alpha:127},bands),
    [[15,120],[50,120],[85,120],[0,0],[80,120],[115,120]]);
  const circle = sample({...op,type:'imgmask',mask:1,alpha:128},[{x:10,y:7,w:6,h:6}]);
  assert.equal(circle[0][1],0);
  assert.equal(circle[14][1],120);
  assert.equal(circle[35][1],0);
});

test('diagonal wipes preserve nested clips without leaking to later siblings', t=>{
  const s = project(t,`const Scene=()=> <>
    <S>
      <S.Sequence durationInFrames={12}><R.AbsoluteFill style={{backgroundColor:'#880000'}}/></S.Sequence>
      <S.Transition presentation={wipe({direction:'from-top-left'})} timing={linearTiming({durationInFrames:4})}/>
      <S.Sequence durationInFrames={12}>
        <div style={{position:'absolute',top:5,left:5,width:12,height:10,overflow:'hidden'}}>
          <div style={{position:'absolute',top:0,left:0,width:100,height:100,backgroundColor:'#008800'}}/>
        </div>
      </S.Sequence>
    </S>
    <div style={{position:'absolute',top:43,left:68,width:10,height:5,backgroundColor:'#000066'}}/>
  </>`);
  const {ops} = s.renderSceneIR(10,'Scene');
  assert.deepEqual(sample(ops,9,9),[0,136,0]);
  assert.deepEqual(sample(ops,21,9),[0,0,0]);
  assert.deepEqual(sample(ops,72,40),[136,0,0]);
  assert.deepEqual(sample(ops,72,45),[0,0,102]);
});

for (const kind of ['clockWipe','iris']) {
  test(kind+' reveals incoming foreground and leaves the previous scene behind transparent areas',t=>{
    const s = project(t,`const Scene=()=> <S>
      <S.Sequence durationInFrames={12}><R.AbsoluteFill style={{backgroundColor:'#880000'}}/></S.Sequence>
      <S.Transition presentation={${kind}({width:80,height:50})} timing={linearTiming({durationInFrames:8})}/>
      <S.Sequence durationInFrames={12}>
        <div style={{position:'absolute',left:6,top:0,width:68,height:50,backgroundColor:'#008800'}}/>
      </S.Sequence>
    </S>`);
    for (let step=0;step<8;step++) {
      const ir = s.renderSceneIR(4+step,'Scene');
      assert.ok(!ir.warnings.some(w=>w.includes('approximated')));
      for (let y=0;y<50;y++) for (let x=0;x<80;x++) {
        const u=x+0.5-40,v=y+0.5-25;
        const turn = (1+Math.atan2(u,-v)/(2*Math.PI))%1;
        const progress = kind==='iris' ? Math.hypot(u,v)/Math.hypot(40,25) : turn;
        if (Math.abs(progress-step/8)<1e-10) continue;
        const inside = x>=6 && x<74 && progress<step/8;
        assert.deepEqual(sample(ir.ops,x,y),inside ? [0,136,0] : [136,0,0],kind+' '+[step,x,y]);
      }
    }
  });
}

test('a 4K reveal only repeats a label across the rows that could contain ink',()=>{
  const bounds={x:0,y:0,w:3840,h:2160};
  const text={type:'text',text:'Label',y:690,cx:1920,sizePx:24};
  const ops=[text];
  const radial={kind:'iris',progress:0.52,width:3840,height:2160};
  const matrix={a:1,b:0,c:0,d:1};
  clipRadialLayers(ops,0,radial,matrix,[1920,1080],bounds);
  const copies = ops.filter(op=>op.type==='text').length;
  assert.ok(copies>0 && copies<=50,'unexpected directive count '+copies);
  assert.equal(ops.at(-1).type,'unclip');
  const full = [text];
  clipRadialLayers(full,0,{...radial,progress:1},matrix,[1920,1080],bounds);
  assert.deepEqual(full,[text]);
});

test('rotated and skewed clock sectors retain disconnected spans and the parent clip',()=>{
  const m={a:0.7,b:0.85,c:-0.8,d:0.4};
  const det = m.a*m.d-m.b*m.c;
  const bounds={x:4,y:5,w:72,h:40};
  for (const progress of [0.14,0.46,0.72,0.92,1]) {
    const ops = [{type:'bg',top:[0,0,0]},{type:'rect',x:0,y:0,w:80,h:50,color:[255,0,0,255]}];
    clipRadialLayers(ops,1,{kind:'clockWipe',width:42,height:24,progress},m,[40,25],bounds,bounds);
    for (let y=0;y<50;y++) for (let x=0;x<80;x++) {
      const dx=x+0.5-40,dy=y+0.5-25;
      const u=(m.d*dx-m.c*dy)/det, v=(m.a*dy-m.b*dx)/det;
      const turn=(1+Math.atan2(u,-v)/(2*Math.PI))%1;
      const r=Math.hypot(u,v)-Math.hypot(21,12);
      if (Math.min(Math.abs(r),turn,1-turn,Math.abs(turn-progress))<1e-10) continue;
      const inside=x>=4 && x<76 && y>=5 && y<45 && r<0 && turn<progress;
      assert.equal(sample(ops,x,y)[0],inside?255:0,'at '+[x,y,progress]);
    }
  }
});
