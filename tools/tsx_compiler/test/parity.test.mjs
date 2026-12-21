import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import {createRequire} from 'node:module';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {createSession} from '../src/compiler.mjs';
import {createPresentationModules} from '../src/loader.mjs';
import {createLayoutUtilsShim} from '../src/layout_utils.mjs';
import {canvasAvailable} from '../preview/binding.mjs';
import {shaderAvailable} from '../shaders/webgl.mjs';
import {effectPackage} from '../shaders/effects.mjs';
import {createRuntime, renderCompositionTree} from '../src/runtime.mjs';
import {clipConvexLayers} from '../src/svg_clip.mjs';

const require = createRequire(import.meta.url);
const upstream = require('remotion');
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');
const here = fileURLToPath(new URL('../', import.meta.url));
const entry = path.join(here, 'fixtures/Signal.tsx');
const signal = createSession(entry, {ttf: false});

test('layout-utils shares a requested font and weight across measurement, fitting and wrapping',()=>{
  const api = createLayoutUtilsShim({
    resolveFont: ({fontFamily,fontWeight})=>({
      measureWidth: (text,size)=>[...text].length * size *
        (fontFamily==='monospace' ? 3 : fontWeight>=600 ? 2 : 1),
    }),
  });
  assert.equal(api.measureText('HELLO',40).width,146);
  assert.equal(api.measureText({text:'HELLO',fontSize:40}).width,146);
  const style = {fontFamily:'sans-serif',fontWeight:'bold',fontSize:10};
  assert.equal(api.default.measureText({...style,text:'AB'}).width,40);
  assert.equal(api.measureText({...style,text:'AB',fontWeight:'400'}).width,20);
  assert.equal(api.measureText({...style,text:'AB',fontFamily:'monospace'}).width,60);
  assert.equal(api.measureText({...style,text:'A😀B',letterSpacing:1}).width,62);
  assert.equal(api.fitText({...style,text:'ß',textTransform:'uppercase',withinWidth:40}).fontSize,10);
  assert.deepEqual(api.fitTextOnNLines({...style,text:'aa aa',maxLines:2,maxBoxWidth:40}),
    {fontSize:10,lines:['aa','aa']});
  assert.deepEqual(api.fitTextOnNLines({...style,text:'a a',maxLines:2,maxBoxWidth:60,
    maxFontSize:10,letterSpacing:2}),{fontSize:10,lines:['a','a']});
  const box = api.fillTextBox({...style,maxBoxWidth:40,maxLines:2});
  assert.deepEqual(box.add({text:'A'}),{exceedsBox:false,newLine:false});
  assert.deepEqual(box.add({text:'BB',fontWeight:400}),{exceedsBox:false,newLine:false});
  assert.deepEqual(box.add({text:'CC'}),{exceedsBox:false,newLine:true});
  assert.deepEqual(box.add({text:'D'}),{exceedsBox:true,newLine:false});
  assert.equal(createLayoutUtilsShim().measureText({...style,text:'HELLO',fontSize:40}).width,146);
});

const temp = (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'zc-parity-'));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true}));
  return dir;
};
function project(t, body, imports = '') {
  const file = path.join(temp(t), 'Scene.tsx');
  fs.writeFileSync(file, `import React from 'react';
    import * as R from 'remotion';
    ${imports}
    const Scene = () => { ${body} };
    export const Root = () => <R.Composition id="Scene" component={Scene}
      width={300} height={180} durationInFrames={16} fps={24}/>;`);
  return createSession(file, {ttf: false});
}
const byColor = (ir, red) => ir.ops.filter(op => op.color?.[0] === red);

test('the offline compatibility report accounts for every transition exactly once',()=>{
  const report = JSON.parse(execFileSync(process.execPath,[path.join(here,'scripts/parity.mjs')],{encoding:'utf8'}));
  assert.equal(report.reference,upstream.VERSION);
  assert.deepEqual(report.mismatched,[]);
  assert.equal(report.namesPresent+report.missing.length,Object.keys(upstream).length);
  assert.deepEqual(report.interactive,{upstream:35,missing:[]});
  assert.ok(report.renderModeOnly.includes('Interactive'));
  const effects = effectPackage();
  const available = Boolean(effects && canvasAvailable() && shaderAvailable());
  assert.deepEqual(report.effects,{
    installed:effects?.version ?? null, available,
    subpaths:available ? 91 : 0, factories:available ? 92 : 0,
  });
  const {direct,missing,fallbacks} = report.presentations;
  assert.ok(direct.includes('iris') && direct.includes('clock-wipe') && direct.includes('push-cut'));
  if (canvasAvailable()) {
    assert.ok(direct.includes('flip') && direct.includes('cube'));
    assert.deepEqual(report.presentations.requiresSkia.filter(id=>!report.presentations.requiresWebGL.includes(id)),['cube','flip']);
  } else {
    assert.equal(fallbacks.flip,'fade');
    assert.ok(missing.includes('cube'));
  }
  const bare = createPresentationModules(()=>false).byName;
  assert.equal(bare.flip().kind,'fade');
  assert.match(bare.flip().approximatedWith,/preview/);
  assert.ok(bare.cube().unavailable);
  const skiaOnly = createPresentationModules(()=>true,()=>false).subpaths;
  const shaders = report.presentations.requiresWebGL;
  assert.equal(shaders.length,12);
  for (const id of shaders) {
    assert.ok(report.presentations.requiresSkia.includes(id));
    assert.ok(skiaOnly[id].default().unavailable,id);
    assert.ok((canvasAvailable() && shaderAvailable() ? direct : missing).includes(id),id);
  }
  const actual = [...direct,...missing,...Object.keys(fallbacks)].sort();
  const expected = Object.keys(require('@remotion/transitions/package.json').exports)
    .filter(key=>key.startsWith('./') && key!=='./package.json').map(key=>key.slice(2)).sort();
  assert.deepEqual(actual,expected);
  assert.equal(report.presentations.upstream,expected.length);
});

test('existing composition sets compile at the start, midpoint and last frame', async () => {
  for (const file of ['fixtures/Root.tsx', 'fixtures_p2_extra/RootExtra.tsx']) {
    const session = createSession(path.join(here, file), {ttf: false});
    for (const comp of await session.resolveCompositions()) {
      for (const f of new Set([0, Math.floor(comp.durationInFrames / 2), comp.durationInFrames - 1])) {
        const ir = await session.renderSceneIRAsync(f, comp);
        assert.doesNotMatch(session.irToRscene(ir), /NaN|Infinity|undefined/, comp.id + ' frame ' + f);
      }
    }
  }
});

test('CSS rotation preserves the area of an SVG rectangle and rotates its corners', t => {
  const s = project(t, `return <svg width={100} height={100} style={{transform:'rotate(45deg)'}}>
    <rect x={30} y={30} width={40} height={40} fill="#410000"/></svg>`);
  const rects = byColor(s.renderSceneIR(0, 'Scene'), 65);
  const area = rects.reduce((sum, r) => sum + r.w * r.h, 0);
  assert.ok(Math.abs(area - 1600) < 60, String(area));
  assert.ok(Math.max(...rects.map(r => r.w)) > 50);
  assert.ok(Math.min(...rects.map(r => r.w)) < 5);
});

test('shapes and Solid respect visibility and their own active frame ranges', t => {
  const s = project(t, `return <>
    <R.Solid from={3} durationInFrames={4} width={55} height={35} color="#780000" />
    <Circle radius={20} from={1} durationInFrames={2} pathStyle={{fill:'#320000'}}/>
    <Circle radius={30} hidden fill="#880000"/>
  </>`, "import {Circle} from '@remotion/shapes';");
  for (const f of [0,1,2,3,6,7]) {
    const ir = s.renderSceneIR(f, 'Scene');
    assert.equal(byColor(ir, 120).length > 0, f >= 3 && f < 7);
    assert.equal(byColor(ir, 50).length > 0, f === 1 || f === 2);
    assert.equal(byColor(ir, 136).length, 0);
  }
});

test('Solid paints above its CSS background and obeys loop and speed', t => {
  const s = project(t, `return <>
    <R.Solid width={80} height={35} color="#6e0000" style={{backgroundColor:'#320000'}}
      from={2} durationInFrames={4} loop playbackRate={2}/>
    <R.Solid width={80} height={35} color="#700000" style={{background:'linear-gradient(red, blue)'}}
      from={3} durationInFrames={6} playbackRate={2}/>
  </>`);
  for (const f of [0, 2, 3, 5, 6, 9, 15]) {
    const ir = s.renderSceneIR(f, 'Scene');
    assert.equal(byColor(ir, 110).length > 0, f >= 2);
    assert.equal(byColor(ir, 112).length > 0, f >= 3 && f < 6);
    if (f >= 2) {
      const paint = byColor(ir, 110)[0];
      assert.deepEqual([paint.w, paint.h], [80,35]);
      assert.ok(ir.ops.indexOf(paint) > ir.ops.indexOf(byColor(ir, 50)[0]));
    }
  }
});

test('rounded Solid clips its paint and keeps a partial background off the canvas', t => {
  const s = project(t, `return <R.Solid width={100} height={100} color="#9a0000"
    style={{borderRadius:50,backgroundColor:'#510000'}}/>`);
  const ir = s.renderSceneIR(0,'Scene');
  assert.deepEqual(ir.ops[0].top,[0,0,0]);
  for (const red of [81,154]) {
    const [layer] = byColor(ir,red);
    assert.equal(layer.type,'circle');
    assert.equal(layer.r,50);
  }
});

test('nested rate changes, trims, loops and freeze share the composition clock', async t => {
  const session = project(t, `const Clock=()=> <div>{String(R.useCurrentFrame())}</div>;
    return <R.Sequence from={2} playbackRate={2} durationInFrames={8} loop>
      <R.Sequence from={2} trimBefore={1} playbackRate={0.5}>
        <Clock/><R.Marker from={2}>point</R.Marker>
      </R.Sequence>
      <R.Sequence freeze={7}><Clock/></R.Sequence>
    </R.Sequence>`);
  const times = f => session.renderSceneIR(f, 'Scene').ops.filter(o=>o.type==='text').map(o=>o.text);
  assert.deepEqual(times(1), []);
  assert.deepEqual(times(2), ['7']);
  assert.deepEqual(times(3), ['1','7']);
  assert.deepEqual(times(4), ['2','7']);
  assert.deepEqual(times(6), ['7']);
  assert.deepEqual((await session.collectMarkers('Scene')).map(m=>m.from), [4,8,12]);
});

test('installed version and deterministic motion primitives match the public API', () => {
  const r = signal.runtime.Remotion;
  assert.equal(r.VERSION, upstream.VERSION);
  for (const frame of [-5, 0, 1, 12, 20, 45, 90]) {
    const args = {frame, fps: 30, config: {stiffness: 180, damping: 14}, durationInFrames: 35};
    assert.equal(r.spring(args), upstream.spring(args));
    assert.equal(r.random('seed-' + frame), upstream.random('seed-' + frame));
    const input = [frame, [0, 15, 60], [0, 90, 100], {extrapolateRight: 'clamp'}];
    assert.equal(r.interpolate(...input), upstream.interpolate(...input));
    const colors = [frame, [0, 45], ['#396eff', '#ffbf42']];
    assert.equal(r.interpolateColors(...colors), upstream.interpolateColors(...colors));
  }
});

test('TSX modules, VTT cues, path progress, marker offsets and sync/async IR', async () => {
  const frames = [0, 15, 29, 30, 59].map(f => signal.renderSceneIR(f, 'Signal'));
  assert.deepEqual(frames.map(ir => ir.ops.find(op => op.type === 'text').text),
    ['01 / LISTEN', '01 / LISTEN', '01 / LISTEN', '02 / REPLY', '02 / REPLY']);
  assert.equal(byColor(frames[0], 101).length, 0);
  assert.ok(byColor(frames[1], 101).length > 0);
  assert.ok(byColor(frames[1], 101).length < byColor(frames[3], 101).length);
  assert.notDeepEqual(byColor(frames[0], 255), byColor(frames[1], 255));
  assert.deepEqual(await signal.renderSceneIRAsync(30, 'Signal'), frames[3]);
  assert.equal(frames[3].markers[1].from, 30);
  assert.equal(signal.renderSceneIR(0, 'Signal').markers.length, 1);
  assert.deepEqual(frames[0].warnings, []);
  const markers = JSON.parse(execFileSync(process.execPath, [
    path.join(here, 'cli.mjs'), 'markers', entry, '--comp', 'Signal',
  ]));
  assert.deepEqual(markers, [
    {from: 0, durationInFrames: 1, color: '#0b84f3', name: 'Trace', note: 'Signal starts'},
    {from: 30, durationInFrames: 12, color: '#ff754a', note: 'Reply'},
  ]);
  const {text} = signal.buildFrameRscene('Signal', {start: 29, end: 31});
  assert.match(text, /RENDER raw 29 31/);
  assert.match(text, /01 \/ LISTEN/);
  assert.match(text, /02 \/ REPLY/);
  assert.doesNotMatch(text, /Signal starts|NaN|undefined/);
});

test('caption serializers, timed pages, noise and path functions resolve from TSX', t => {
  const session = project(t, 'return null;', `
    import {parseSrt, serializeVtt, parseVtt, serializeSrt, createTikTokStyleCaptions} from '@remotion/captions';
    import {noise3D, noise4D} from '@remotion/noise';
    import {getLength, getPointAtLength} from '@remotion/paths';
    const {captions} = parseSrt({input: '1\\n00:00:00,100 --> 00:00:00,900\\n世界 🎥\\n'});
    export const vtt = serializeVtt({lines: [captions]});
    export const srt = serializeSrt({lines: [parseVtt({input:vtt}).captions]});
    export const {pages} = createTikTokStyleCaptions({captions, combineTokensWithinMilliseconds:200});
    export const noise = [noise3D('a',1,2,3), noise4D('b',1,2,3,4)];
    export const length = getLength('M0 0 L30 40');
    export const point = getPointAtLength('M0 0 L30 40',25);
  `);
  const mod = session.loader.entryModule;
  assert.match(mod.vtt, /^WEBVTT[\s\S]*00:00:00\.100 --> 00:00:00\.900\n世界 🎥/);
  assert.match(mod.srt, /00:00:00,100 --> 00:00:00,900\n世界 🎥/);
  assert.equal(mod.pages[0].startMs, 100);
  assert.equal(mod.length, 50);
  assert.deepEqual(mod.point, {x: 15, y: 20});
  const {noise3D, noise4D} = require('@remotion/noise');
  assert.deepEqual([...mod.noise], [noise3D('a',1,2,3), noise4D('b',1,2,3,4)]);
});

const shapes = {
  Arrow: {length: 90, headLength: 30, headWidth: 50, shaftWidth: 20},
  Callout: {width: 150, height: 60, pointerLength: 20},
  Circle: {radius: 35}, Ellipse: {rx: 35, ry: 20}, Heart: {height: 80},
  Pie: {radius: 38, progress: 0.6}, Polygon: {points: 6, radius: 36},
  Rect: {width: 65, height: 45, cornerRadius: 8}, Spark: {width: 64, height: 70},
  Star: {points: 5, innerRadius: 21, outerRadius: 37}, Triangle: {length: 75, direction: 'up'},
};
const referenceShapes = require('@remotion/shapes');
test('no upstream shape component goes untested', () => {
  assert.deepEqual(Object.keys(shapes).sort(), Object.keys(referenceShapes).filter(k => !k.startsWith('make')).sort());
});
for (const [name, props] of Object.entries(shapes)) {
  test(name + ' geometry matches server-rendered Remotion SVG and paints a frame', t => {
    const s = project(t, `return <${name} {...${JSON.stringify(props)}} fill="#3cb371" />;`,
      `import {${name}} from '@remotion/shapes';`);
    const [svg] = renderCompositionTree(s.runtime, s.getComposition('Scene'), 0, {}).nodes;
    const html = renderToStaticMarkup(React.createElement(referenceShapes[name], {...props, fill: '#3cb371'}));
    assert.equal(svg.props.viewBox, html.match(/viewBox="([^"]+)"/)[1]);
    assert.equal(svg.children[0].props.d, html.match(/ d="([^"]+)"/)[1]);
    const ir = s.renderSceneIR(0, 'Scene');
    assert.ok(byColor(ir, 60).length > 0);
    assert.doesNotMatch(s.irToRscene(ir), /NaN|Infinity/);
  });
}

test('public tree is stable, sorted, nested and isolated across frames', t => {
  const dir = temp(t);
  fs.mkdirSync(path.join(dir, 'assets'));
  fs.writeFileSync(path.join(dir, 'z.txt'), 'z');
  fs.writeFileSync(path.join(dir, 'assets', 'title.txt'), '字幕');
  fs.symlinkSync(dir, path.join(dir, 'cycle'), 'dir');
  const r = createRuntime({publicDir: dir}).Remotion;
  const files = r.getStaticFiles();
  assert.deepEqual(files.map(f => f.name), ['assets/title.txt', 'z.txt']);
  assert.equal(files[0].src, r.staticFile('assets/title.txt'));
  assert.equal(files[0].sizeInBytes, 6);
  assert.ok(files[0].lastModified > 0);
  files[0].name = 'changed';
  assert.equal(r.getStaticFiles()[0].name, 'assets/title.txt');
  assert.deepEqual(createRuntime().Remotion.getStaticFiles(), []);
});

test('environment, delay handles, nested freeze scope and HTML video alias', t => {
  const s = project(t, `
    const {delayRender, continueRender} = R.useDelayRender();
    continueRender(delayRender("ready"));
    const Label = () => <span>{R.useIsInsideNonPremountFreeze() ? "frozen" : "live"}</span>;
    return <><R.Freeze frame={2}><Label /></R.Freeze><Label /></>;
  `);
  const r = s.runtime.Remotion;
  assert.deepEqual(r.useRemotionEnvironment(), {...upstream.getRemotionEnvironment(), isRendering: true});
  assert.deepEqual(r.getRemotionEnvironment(), r.useRemotionEnvironment());
  assert.equal(r.usePixelDensity(), 1);
  assert.equal(r.useCurrentScale(), 1);
  assert.equal(r.Html5Video, r.Video);
  assert.deepEqual(s.renderSceneIR(4, 'Scene').ops.filter(o => o.type === 'text').map(o => o.text), ['frozen', 'live']);
});

test('nested sequence, loop, series and freeze markers have composition-relative times', async t => {
  const s = project(t, `return <R.Sequence from={2}>
    <R.Loop durationInFrames={5} times={2}>
      <R.Freeze frame={1}><R.Marker from={1}>tick</R.Marker></R.Freeze>
    </R.Loop>
    <R.Series><R.Series.Sequence durationInFrames={3} />
      <R.Series.Sequence durationInFrames={4} offset={-1}><R.Marker from={1}>cut</R.Marker></R.Series.Sequence>
    </R.Series>
    <R.Marker from={18}>outside</R.Marker>
  </R.Sequence>;`);
  assert.deepEqual((await s.collectMarkers('Scene')).map(m => [m.from, m.note]), [[3,'tick'],[5,'cut'],[8,'tick']]);
});

test('marker endpoints use the full parent clock, even beyond the root duration in source frames', async t => {
  const s = project(t, `return <>
    <R.Sequence playbackRate={2}><R.Marker from={4} durationInFrames={6}>fast</R.Marker></R.Sequence>
    <R.Sequence playbackRate={10}>
      <R.Sequence playbackRate={()=>1}><R.Marker from={154} durationInFrames={4}>late</R.Marker></R.Sequence>
    </R.Sequence>
    <R.Sequence from={2} playbackRate={f=>f===0?1:2}>
      <R.Marker from={0} durationInFrames={5}>ramp</R.Marker>
    </R.Sequence>
  </>`);
  const markers = await s.collectMarkers('Scene');
  assert.deepEqual(markers.map(m=>m.note),['fast','ramp','late']);
  assert.deepEqual(markers.slice(0,2).map(m=>[m.from,m.durationInFrames]),[[2,3],[2,3]]);
  assert.equal(markers[2].from,15.4);
  assert.ok(Math.abs(markers[2].durationInFrames-0.4)<1e-12);
});

test('invalid marker and malformed solid effects fail explicitly', t => {
  for (const [jsx, msg] of [['<R.Marker from={2} durationInFrames={0}/>', /positive integer/],
    ['<R.Solid width={80} height={20} effects={[{}]}/>', /effects/]]) {
    const s = project(t, 'return ' + jsx);
    assert.throws(() => s.renderSceneIR(0, 'Scene'), msg);
  }
});

test('animated paths carry dash phase through a corner and reset on a new subpath', t => {
  const s = project(t, `return <svg width={150} height={100}>
    <g fill="none" stroke="#c86432" strokeWidth={2} strokeDasharray="50 50">
      <path d="M0 0 H40 V60 M60 10 H140" />
    </g></svg>`);
  assert.deepEqual(byColor(s.renderSceneIR(0, 'Scene'), 200).map(o => [o.x,o.y,o.w,o.h]),
    [[0,-1,40,2],[39,0,2,10],[60,9,50,2]]);
});

test('a dash survives a fine polyline and a zero-length gap', t => {
  const s = project(t, `return <svg width={100} height={80}>
    <polyline points={Array.from({length:81}, (_,i)=> (10+i/4)+',30').join(' ')}
      fill="none" stroke="#650000" strokeWidth={2} strokeDasharray="5 0 5 10"/>
  </svg>`);
  const rgb = byColor(s.renderSceneIR(0, 'Scene'), 101);
  assert.ok(rgb.some(o=>(o.cx ?? o.x) === 15));
  assert.ok(rgb.every(o=>(o.cx ?? o.x) <= 20));
});

test('a rotated viewport clips an oversized fill to its diamond, unless overflow is visible', t => {
  const s = project(t, `return <svg width={40} height={40}
      style={{position:'absolute',left:50,top:50,transform:'rotate(45deg)',...R.getInputProps()}}>
    <rect x={-100} y={-100} width={240} height={240} fill="#900000" />
  </svg>`);
  const boxes = props => byColor(s.renderSceneIR(0, 'Scene', props), 144);
  const covers = (ops,x,y) => ops.some(o=>x>=o.x && x<o.x+o.w && y>=o.y && y<o.y+o.h);
  for (const props of [{}, {overflow:'hidden'}]) {
    const ops = boxes(props);
    assert.ok(covers(ops,70,70) && covers(ops,70,44));
    assert.equal(covers(ops,50,50),false);
    assert.equal(covers(ops,95,95),false);
    assert.equal(covers(ops,70,100),false);
  }
  assert.equal(covers(boxes({overflow:'visible'}),50,50),true);
});

test('rotated clipping agrees with inverse-transformed pixel centers and restores its parent', () => {
  const parent = {x: 8, y: 11, w: 44, h: 41};
  for (const angle of [0.2, 0.67, 1.57, 2.9, 4.5]) {
    const c = Math.cos(angle), s = Math.sin(angle);
    const corners = [[-21,-15],[21,-15],[21,15],[-21,15]].map(([x,y])=>
      [32 + c*x - s*y, 32 + s*x + c*y]);
    const ops = [{type:'rect',x:0,y:0,w:64,h:64,radius:0}];
    clipConvexLayers(ops,0,corners,parent,parent);
    const pixels = new Uint8Array(64*64);
    for (const op of ops) {
      for (let y=op.y; y<op.y+op.h; y++) {
        for (let x=op.x; x<op.x+op.w; x++) pixels[y*64+x]++;
      }
    }
    for (let y=0; y<64; y++) for (let x=0; x<64; x++) {
      const dx=x+0.5-32, dy=y+0.5-32;
      const covered = x>=8 && x<52 && y>=11 && y<52 &&
        Math.abs(c*dx+s*dy)<21 && Math.abs(-s*dx+c*dy)<15;
      assert.equal(pixels[y*64+x],Number(covered),angle+' at '+x+','+y);
    }
    const textOps = [{type:'text', text:'WIDE'}];
    clipConvexLayers(textOps,0,corners,parent,parent);
    assert.deepEqual(textOps.at(-1),{type:'clip',...parent});
    assert.equal(textOps[0].type,'clip');
    assert.equal(textOps[1].type,'text');
  }
});

test('root paint styles cascade, zero strokes disappear and odd dash arrays repeat', t => {
  const s = project(t, `return <svg width={120} height={80} fill="none"
    stroke="#ff0000" style={{stroke:'#940000',strokeWidth:0}}>
    <circle cx={40} cy={10} r={6}/><rect x={5} y={25} width={30} height={20}/>
    <line x1={0} x2={50} y1={60} y2={60} strokeWidth={2}
      strokeDasharray="10" strokeDashoffset={-5} />
  </svg>`);
  const ir = s.renderSceneIR(0, 'Scene');
  assert.deepEqual(byColor(ir, 148).map(o => [o.x, o.w]), [[5,10], [25,10], [45,5]]);
  assert.equal(byColor(ir, 255).length, 0);
});

test('SVG overflow applies inline style, class, presentation attribute and default in order', t => {
  const s = project(t, `return <svg width={50} height={40} {...R.getInputProps()}>
    <rect x={-10} y={-10} width={70} height={60} fill="#cd5399"/></svg>`);
  for (const [props, clipped] of [
    [{}, true],
    [{overflow:'visible'}, false],
    [{className:'overflow-visible'}, false],
    [{className:'overflow-visible', overflow:'hidden'}, false],
    [{className:'overflow-hidden', overflow:'visible'}, true],
    [{className:'overflow-hidden', style:{overflow:'visible'}}, false],
    [{className:'overflow-visible', style:{overflow:'clip'}}, true],
  ]) {
    const ops = s.renderSceneIR(0, 'Scene', props).ops;
    assert.equal(ops.some(op => op.type === 'clip'), clipped, JSON.stringify(props));
    assert.equal(ops.some(op => op.type === 'unclip'), clipped);
  }
});

test('viewBox scaling honors nonzero origin, alignment, slice clipping and none', t => {
  const s = project(t, `return <svg width={120} height={80} viewBox="10 20 40 40"
    preserveAspectRatio={R.getInputProps().mode}>
    <rect x={10} y={20} width={40} height={40} fill="#4267de"/></svg>`);
  for (const [mode, expected] of [['xMidYMid meet',[20,0,80,80]], ['xMaxYMin meet',[40,0,80,80]],
    ['xMidYMax slice',[0,-40,120,120]], ['none',[0,0,120,80]]]) {
    const ir = s.renderSceneIR(0, 'Scene', {mode});
    const [box] = byColor(ir, 66);
    assert.deepEqual([box.x,box.y,box.w,box.h], expected);
    assert.deepEqual(ir.ops.find(o => o.type === 'clip'), {type:'clip',x:0,y:0,w:120,h:80});
    assert.equal(ir.ops.at(-1).type, 'unclip');
  }
});
