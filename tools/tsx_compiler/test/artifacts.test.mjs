import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {createSession} from '../src/compiler.mjs';
import {renderStill,renderVideo} from '../src/render.mjs';

function scene(t,body) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'zc-artifacts-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const file = path.join(dir,'Scene.tsx');
  fs.writeFileSync(file,`import React from 'react';
    import {Artifact,Sequence,Composition,useCurrentFrame,delayRender,continueRender} from 'remotion';
    ${body}
    export const Root=()=> <Composition id="Cards" component={Cards}
      width={48} height={32} fps={12} durationInFrames={12}/>;`);
  const session = createSession(file,{ttf:false,cacheDir:path.join(dir,'cache')});
  // Give every frame a distinct RGB value, even across worker boundaries.
  const bin = path.join(dir,'frames');
  fs.writeFileSync(bin,`#!/usr/bin/env node
    const source = require('node:fs').readFileSync(0,'utf8');
    const [,start,end] = source.match(/RENDER raw ([0-9]+) ([0-9]+)/);
    for (let f=Number(start);f<Number(end);f++) process.stdout.write(Buffer.alloc(48*32*3,f*20));
  `,{mode:0o755});
  return {dir,bin,session,file,comp:'Cards',out:path.join(dir,'cards.mp4')};
}

const timed = `
  const Caption=()=> <>
    <Artifact filename="tracks/cues.vtt" content={'WEBVTT\\n\\nCafé 🌔'} />
    <Artifact filename="bytes.bin" content={new Uint8Array([0,128,255])} />
    <Artifact filename="poster.png" content={Artifact.Thumbnail} />
  </>;
  const Cards=()=> <>
    {useCurrentFrame()===0 ? <Artifact filename="cover.jpg" content={Artifact.Thumbnail}/> : null}
    <Sequence from={8} durationInFrames={1}><Caption/></Sequence>
  </>;`;

test('artifact IR preserves bytes, local time and absolute time with no visual directives',async t=>{
  const {session,comp} = scene(t,timed);
  const ir = session.renderSceneIR(8,comp);
  assert.deepEqual(ir.artifacts.map(a=>[a.filename,a.contentType,a.frame,a.compositionFrame]),[
    ['tracks/cues.vtt','text',0,8],['bytes.bin','binary',0,8],['poster.png','thumbnail',0,8],
  ]);
  assert.equal(ir.artifacts[1].content,'AID/');
  assert.doesNotMatch(session.irToRscene(ir),/cues|poster|Café/);
  assert.equal(session.renderSceneIR(9,comp).artifacts,undefined);
  assert.deepEqual((await session.renderSceneIRAsync(8,comp)).artifacts,ir.artifacts);
  const range = {start:2,end:11};
  assert.deepEqual(session.buildFrameRscene(comp,range).artifacts,ir.artifacts);
  assert.deepEqual((await session.buildFrameRsceneAsync(comp,range)).artifacts,ir.artifacts);
});

test('delayRender retries keep only the completed pass',async t=>{
  const {session,comp} = scene(t,`let ready=false;
    const Cards=()=>{
      if (!ready) {
        const handle=delayRender('caption');
        setTimeout(()=>{ready=true;continueRender(handle);},5);
      }
      return <Artifact filename="caption.txt" content={ready?'final':'draft'}/>;
    };`);
  const ir = await session.renderSceneIRAsync(0,comp);
  assert.equal(ir.attempts,2);
  assert.deepEqual(ir.artifacts.map(a=>a.content),['final']);
});

test('workers extract a thumbnail from the right raw frame and emit only mounted sidecars',async t=>{
  const opts = scene(t,timed);
  const args = {...opts,frames:{start:2,end:11},concurrency:3,muted:true};
  const {artifactsDir,artifacts} = await renderVideo(args);
  assert.equal(artifacts.length,3);
  assert.equal(fs.readFileSync(path.join(artifactsDir,'tracks/cues.vtt'),'utf8'),'WEBVTT\n\nCafé 🌔');
  assert.deepEqual(fs.readFileSync(path.join(artifactsDir,'bytes.bin')),Buffer.from([0,128,255]));
  const rgb = execFileSync('ffmpeg',['-v','error','-i',path.join(artifactsDir,'poster.png'),
    '-pix_fmt','rgb24','-f','rawvideo','-']);
  assert.deepEqual(rgb,Buffer.alloc(48*32*3,160));
  assert.equal(fs.existsSync(path.join(artifactsDir,'cover.jpg')),false);
  fs.writeFileSync(path.join(artifactsDir,'keep.txt'),'mine');
  const again = await renderVideo(args);
  assert.notEqual(artifactsDir,again.artifactsDir);
  assert.equal(fs.readFileSync(path.join(artifactsDir,'keep.txt'),'utf8'),'mine');
});

test('still renders can return bytes in memory or emit JPEG sidecars',async t=>{
  const opts = scene(t,timed);
  const memory = await renderStill({...opts,frame:8});
  assert.deepEqual(memory.artifacts[2].content,memory.png);
  const ready = await renderStill({...opts,frame:0,outPng:path.join(opts.dir,'cover.png')});
  const {artifactsDir} = ready;
  assert.deepEqual(fs.readFileSync(path.join(artifactsDir,'cover.jpg')).subarray(0,2),Buffer.from([255,216]));
});

test('invalid names, unsupported values and thumbnails reject before any file write',t=>{
  for (const name of ['', '/absolute', 'a//b', 'a/../b','..','./x','a\\b','C:/temp','NUL.txt','x.','../escape']) {
    const opts = scene(t,`const Cards=()=> <Artifact filename={${JSON.stringify(name)}} content="x"/>;`);
    assert.throws(()=>opts.session.renderSceneIR(0,opts.comp),/filename/,name);
  }
  for (const value of ['{}','null','new Uint16Array([42])','Artifact.Thumbnail']) {
    const opts = scene(t,`const Cards=()=> <Artifact filename="x.txt" content={${value}}/>;`);
    assert.throws(()=>opts.session.renderSceneIR(0,opts.comp),/Artifact/);
  }
});

test('artifact names stay unique across IR, in-memory stills and frame ranges',async t=>{
  for (const [first,second] of [['a','A'],['a/file','A'],['A','a/file']]) {
    const opts = scene(t,`const Cards=()=> <>
      <Artifact filename="${first}" content="one"/><Artifact filename="${second}" content="two"/>
    </>;`);
    assert.throws(()=>opts.session.renderSceneIR(0,opts.comp),/Duplicate Artifact|conflicts/);
    await assert.rejects(renderStill(opts),/Duplicate Artifact|conflicts/);
  }
  const {session,comp} = scene(t,'const Cards=()=> <Artifact filename="same" content="x"/>;');
  assert.throws(()=>session.buildFrameRscene(comp,{start:0,end:2}),/Duplicate Artifact/);
  await assert.rejects(session.buildFrameRsceneAsync(comp,{start:0,end:2}),/Duplicate Artifact/);
});

test('cancellation and duplicate artifacts never delete a previous export',async t=>{
  const opts = scene(t,'const Cards=()=> <Artifact filename="same.txt" content="x"/>;');
  fs.writeFileSync(opts.out,'previous');
  const cancelFile = path.join(opts.dir,'cancel');
  fs.writeFileSync(cancelFile,'stop');
  await assert.rejects(renderVideo({...opts,cancelFile}),{code:'ERR_CANCELLED'});
  assert.equal(fs.readFileSync(opts.out,'utf8'),'previous');
  await assert.rejects(renderVideo({...opts,frames:{start:0,end:3},concurrency:3}),/Duplicate Artifact/);
  assert.equal(fs.readFileSync(opts.out,'utf8'),'previous');
  assert.deepEqual(fs.readdirSync(opts.dir).filter(f=>f.startsWith('.zerochrome-') || f.endsWith('.artifacts')),[]);
});

test('the renderer SDK keeps files after bridge cleanup and protects existing scene exports',async t=>{
  const {file,bin,dir,out} = scene(t,timed);
  const prior = {...process.env};
  process.env.TMPDIR = process.env.TEMP = process.env.TMP = dir;
  process.env.REMOTION_RATTLE_BIN = bin;
  delete process.env.REMOTION_TSX_BRIDGE_CLI;
  t.after(()=>{
    for (const key of ['TMPDIR','TEMP','TMP','REMOTION_RATTLE_BIN','REMOTION_TSX_BRIDGE_CLI']) {
      if (prior[key]===undefined) delete process.env[key];
      else process.env[key] = prior[key];
    }
  });
  const {default:sdk} = await import('../../../packages/renderer/index.js');
  const options = {input:file,compositionId:'Cards',muted:true};
  const video = await sdk.renderMedia({...options,outputLocation:out,frameRange:[4,10],concurrency:2});
  assert.equal(video.frames,6);
  assert.equal(video.artifacts.length,3);
  const still = await sdk.renderStill({...options,frame:8,output:path.join(dir,'still.png')});
  const memory = await sdk.renderStill({...options,frame:8});
  for (const a of memory.artifacts) {
    assert.deepEqual(a.content,fs.readFileSync(path.join(video.artifactsDir,a.filename)));
    assert.deepEqual(a.content,fs.readFileSync(path.join(still.artifactsDir,a.filename)));
  }
  assert.equal(memory.artifacts.length,3);
  const controller = new AbortController();
  const previous = fs.readFileSync(out);
  const native = {scene:'CONFIG 48 32 12 12\n',outputLocation:out,muted:true};
  await assert.rejects(sdk.renderMedia({...native,cancelSignal:controller.signal,
    onProgress:()=>controller.abort()}),{name:'AbortError'});
  assert.deepEqual(fs.readFileSync(out),previous);
  await assert.rejects(sdk.renderMedia({...native,crf:'invalid'}),/ffmpeg/i);
  assert.deepEqual(fs.readFileSync(out),previous);
  assert.equal((await sdk.renderMedia(native)).frames,12);
  assert.deepEqual(fs.readdirSync(dir).filter(f=>f.startsWith('.zerochrome-')),[]);
});

test('CLI drains large IR payloads and carries only valid download metadata',t=>{
  const {file} = scene(t,`const Cards=()=> <Artifact filename="big.txt"
    content={'z'.repeat(512*1024)} downloadBehavior={{type:'download',fileName:'large.txt'}}/>;`);
  const cli = fileURLToPath(new URL('../cli.mjs',import.meta.url));
  const ir = JSON.parse(execFileSync(process.execPath,[cli,'ir',file,'--comp','Cards','--frame','1']));
  assert.equal(ir.artifacts[0].content.length,512*1024);
  assert.deepEqual(ir.artifacts[0].downloadBehavior,{type:'download',fileName:'large.txt'});
  const {session,comp} = scene(t,`const Cards=()=> <Artifact filename="a" content=""
    downloadBehavior={{type:'other'}}/>;`);
  assert.throws(()=>session.renderSceneIR(0,comp),/downloadBehavior/);
});

test('replacing a private still or movie preserves its access mode',{skip:process.platform==='win32'},async t=>{
  const opts = scene(t,timed);
  const png = path.join(opts.dir,'still.png');
  for (const [file,mode] of [[opts.out,0o600],[png,0o640]]) {
    fs.writeFileSync(file,'previous');
    fs.chmodSync(file,mode);
  }
  await renderStill({...opts,outPng:png,frame:8});
  await renderVideo({...opts,frames:{start:8,end:10}});
  assert.equal(fs.statSync(opts.out).mode & 0o777,0o600);
  assert.equal(fs.statSync(png).mode & 0o777,0o640);
  for (const file of [opts.out,png]) {
    assert.ok(fs.statSync(file).size>8);
    assert.equal(fs.statSync(file+'.artifacts').mode & 0o077,0);
  }
});

test('invalid staged movies and failed final renames leave no published artifacts',async t=>{
  const opts = scene(t,timed);
  const existing = path.join(opts.dir,'occupied.png');
  fs.mkdirSync(existing);
  await assert.rejects(renderStill({...opts,frame:8,outPng:existing}),/EISDIR|ENOTDIR|EEXIST|EPERM/);
  assert.ok(fs.statSync(existing).isDirectory());
  fs.writeFileSync(opts.out,'old');
  const oldPath = process.env.PATH;
  fs.writeFileSync(path.join(opts.dir,'ffmpeg'),`#!/usr/bin/env node
    const fs=require('node:fs');
    fs.readFileSync(0);
    fs.writeFileSync(process.argv.at(-1),'not a movie');`,{mode:0o755});
  process.env.PATH = opts.dir+path.delimiter+oldPath;
  t.after(()=>{process.env.PATH = oldPath;});
  await assert.rejects(renderVideo({...opts,frames:{start:8,end:10}}),/ffprobe/);
  assert.equal(fs.readFileSync(opts.out,'utf8'),'old');
  assert.deepEqual(fs.readdirSync(opts.dir).filter(f=>f.startsWith('.zerochrome-') || f.endsWith('.artifacts')),[]);
});

test('failure after frame production also leaves an existing movie untouched',async t=>{
  const opts = scene(t,timed);
  const cancelFile = path.join(opts.dir,'stop');
  fs.writeFileSync(opts.out,'previous');
  await assert.rejects(renderVideo({...opts,cancelFile,onProgress:()=>fs.writeFileSync(cancelFile,'stop')}),{code:'ERR_CANCELLED'});
  assert.equal(fs.readFileSync(opts.out,'utf8'),'previous');
  await assert.rejects(renderVideo({...opts,crf:'invalid'}),/ffmpeg/i);
  assert.equal(fs.readFileSync(opts.out,'utf8'),'previous');
  assert.deepEqual(fs.readdirSync(opts.dir).filter(f=>f.startsWith('.zerochrome-') || f.endsWith('.artifacts')),[]);
});
