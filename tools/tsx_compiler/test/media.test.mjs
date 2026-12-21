import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {createSession} from '../src/compiler.mjs';
import {renderVideo, renderAudioWav} from '../src/render.mjs';
import {fileURLToPath} from 'node:url';

function project(t, jsx, {fps = 6, imports = '', prepare} = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'zc-timing-'));
  t.after(() => fs.rmSync(dir, {recursive:true, force:true}));
  const frames = path.join(dir,'frames');
  fs.mkdirSync(frames);
  for (let i = 0; i < 6; i++) {
    fs.writeFileSync(path.join(frames, String(i).padStart(4,'0') + '.ppm'),
      Buffer.concat([Buffer.from('P6\n4 4\n255\n'), Buffer.alloc(48, i * 40)]));
  }
  prepare?.(dir);
  const file = path.join(dir,'Scene.tsx');
  fs.writeFileSync(file, `import React from 'react';
    import * as R from 'remotion';
    ${imports}
    const Scene = () => <>${jsx}</>;
    export const Root = () => <R.Composition id="Scene" component={Scene}
      width={48} height={32} durationInFrames={24} fps={${fps}}/>;`);
  return {dir, session:createSession(file, {ttf:false, cacheDir:path.join(dir,'cache')})};
}

const images = ir => ir.ops.filter(o => o.type === 'img' || o.type === 'sprite');
const frameAt = (s,f,props = {}) => {
  const [img] = images(s.renderSceneIR(f,'Scene',props));
  return img ? Number(path.basename(img.path,'.ppm')) : null;
};
const range = (s, n) => Array.from({length:n}, (_,f) => frameAt(s,f));

test('Video follows the local Sequence clock and holds the last untrimmed frame', t => {
  const {session:s} = project(t,'<R.Sequence from={2}><R.Video src="frames"/></R.Sequence>');
  assert.deepEqual(range(s,10),[null,null,0,1,2,3,4,5,5,5]);
});

test('nested Loop, Freeze, negative starts and playback speed reach the decoder', t => {
  const {session:s} = project(t,`<R.Sequence from={-1}>
    <R.Loop durationInFrames={4}><R.Freeze frame={2} active={f=>f===1}>
      <R.OffthreadVideo src="frames" playbackRate={1.5}/>
    </R.Freeze></R.Loop>
  </R.Sequence>`);
  assert.deepEqual(range(s,8),[3,3,4,0,3,3,4,0]);
});

test('modern Video supports source range, rate callbacks and loop behavior', t => {
  const {session:s} = project(t,`<Video src="frames" from={1} trimBefore={1}
    durationInFrames={3} playbackRate={f=>f===0?2:1} loop {...R.getInputProps()}/>`,
    {imports:"import {Video} from '@remotion/media';"});
  assert.deepEqual(range(s,7),[null,1,3,1,3,1,3]);
  assert.deepEqual([3,4,5,6].map(f=>frameAt(s,f,{loopBehavior:'extend'})), [1,2,3,1]);
  assert.equal(frameAt(s,3,{loop:false}), null);
  assert.equal(frameAt(s,1,{hidden:true}), null);
});

test('legacy source trims and modern duration use the earlier exclusive end', t => {
  const {session:s} = project(t,`<R.Html5Video src="frames" startFrom={1} endAt={5}
    durationInFrames={2} playbackRate={0.5} {...R.getInputProps()}/>`);
  assert.deepEqual(range(s,6), [1,1,2,2,null,null]);
  assert.equal(frameAt(s,6,{loop:true}),2);
  assert.throws(()=>frameAt(s,0,{trimBefore:1}), /startFrom/);
  assert.throws(()=>frameAt(s,0,{endAt:1}), /trim|endAt/);
  assert.throws(()=>frameAt(s,0,{playbackRate:0}), /playbackRate/);
});

function ffmpeg(dir, args) {
  execFileSync('ffmpeg', ['-v','error','-nostdin','-y', ...args], {cwd:dir});
}
const encode = dir => ffmpeg(dir,['-framerate','6','-i','frames/%04d.ppm','-c:v','ffv1','clip.mkv']);

test('real video sampling respects source timestamps and preserves distinct pixels', t => {
  const {session:s} = project(t, '<R.Video src="clip.mkv" muted {...R.getInputProps()}/>', {fps:12,prepare:encode});
  assert.deepEqual(range(s,13), [0,0,1,1,2,2,3,3,4,4,5,5,5]);
  const colors = [0,2,4,6,8,10].map(f=>fs.readFileSync(images(s.renderSceneIR(f, 'Scene'))[0].path).at(-1));
  assert.deepEqual(colors,[0,40,80,120,160,200]);
  assert.deepEqual([0,1,2,3,4,5].map(f=>frameAt(s,f,{playbackRate:2})),[0,1,2,3,4,5]);
  assert.equal(frameAt(s,12,{loop:true}),0);
  assert.equal(frameAt(s,0,{trimBefore:4}),2);
});

test('source fps above composition fps skips frames and slow motion recovers them', t => {
  const {session:s} = project(t, '<R.Video src="clip.mkv" muted {...R.getInputProps()}/>', {fps:3,prepare:encode});
  assert.deepEqual(range(s,4),[0,2,4,5]);
  assert.deepEqual([0,1,2,3,4,5].map(f=>frameAt(s,f,{playbackRate:0.5})), [0,1,2,3,4,5]);
});

test('a variable-frame-rate clip holds the correct source through a timestamp gap', t => {
  const {session:s} = project(t,'<R.Video src="vfr.mkv" muted loop/>',{fps:10,prepare(dir) {
    ffmpeg(dir,['-framerate','10','-i','frames/%04d.ppm','-vf',"setpts='if(lt(N,2),N,N+2)'",
      '-fps_mode','passthrough','-c:v','ffv1','vfr.mkv']);
  }});
  assert.deepEqual(range(s,10), [0,1,1,1,2,3,4,5,0,1]);
});

test('a partially populated decode cache is repaired between sessions', t => {
  const {session:s, dir} = project(t, '<R.Video src="clip.mkv" muted/>', {prepare:encode});
  const file = images(s.renderSceneIR(3,'Scene'))[0].path;
  fs.unlinkSync(file);
  const next = createSession(path.join(dir,'Scene.tsx'),{ttf:false,cacheDir:path.join(dir,'cache')});
  assert.equal(frameAt(next,3),3);
  assert.equal(fs.readFileSync(file).at(-1),120);
});

function tone(dir) {
  ffmpeg(dir,['-f','lavfi','-i','sine=frequency=440:duration=1','-ar','44100','-ac','2','tone.wav']);
}
const tracks = ops => ops.map(({start,dur,trim,volume})=>[start,dur,trim,volume]);
const mock = fileURLToPath(new URL('../../../tests/p0/scripts/mock-remotion-rattle', import.meta.url));

test('both compilers collect delayed audio exactly once, with a bounded output and source trim', async t => {
  const {session:s} = project(t,`<R.Sequence from={3} durationInFrames={6}>
    <Audio src="tone.wav" from={1} trimBefore={2} durationInFrames={3} volume={0.6}/>
  </R.Sequence>`, {imports:"import {Audio} from '@remotion/media';",prepare:tone});
  const full = s.buildFrameRscene('Scene',{start:0,end:12});
  const asyncFull = await s.buildFrameRsceneAsync('Scene',{start:0,end:12});
  assert.deepEqual(tracks(full.audioOps), [[4,3,2,60]]);
  assert.equal(asyncFull.text,full.text);
  assert.equal(full.text.match(/AUDIO_FILE /g)?.length,1);
  assert.match(full.text,/AUDIO_FILE 4 3 2 60 50 /);
  assert.deepEqual(tracks(s.buildFrameRscene('Scene',{start:5,end:7}).audioOps),[[5,2,3,60]]);
  assert.deepEqual(tracks(s.renderSceneIR(6,'Scene').audioOps),[[6,1,4,60]]);
  assert.deepEqual(tracks(s.renderSceneIR(7,'Scene').audioOps),[]);
});

test('Audio handles looping, gain callbacks, duplicated tracks, muted and frozen clips', t => {
  const {session:s} = project(t,`<R.Audio src="tone.wav" startFrom={1} endAt={3} loop volume={f=>f ? 0.5 : 1}/>
    <R.Html5Audio src="tone.wav" durationInFrames={2}/>
    <R.Audio src="tone.wav" durationInFrames={2}/>
    <R.Audio src="absent.wav" muted/>
    <R.Freeze frame={1}><R.Audio src="tone.wav"/></R.Freeze>`,{prepare:tone});
  const built = s.buildFrameRscene('Scene',{start:0,end:5});
  const got = tracks(built.audioOps);
  assert.deepEqual(got.filter(a=>a[1]===2),[[0,2,0,100],[0,2,0,100]]);
  assert.deepEqual(got.filter(a=>a[1]===1),[[0,1,1,100],[1,1,2,50],[2,1,1,100],[3,1,2,50],[4,1,1,100]]);
  assert.deepEqual(built.warnings,[]);
});

test('the audio stream in a local video follows the video clock unless muted', t => {
  const {session:s} = project(t, '<R.Video src="av.mkv" from={2} trimBefore={1} {...R.getInputProps()}/>',{prepare(dir) {
    tone(dir);
    ffmpeg(dir,['-framerate','6','-i','frames/%04d.ppm','-i','tone.wav','-c:v','ffv1','-c:a','pcm_s16le','av.mkv']);
  }});
  assert.deepEqual(tracks(s.buildFrameRscene('Scene',{start:0,end:10}).audioOps),[[2,5,1,100]]);
  assert.equal(s.renderSceneIR(4,'Scene',{muted:true}).audioOps.length,0);
  assert.equal(images(s.renderSceneIR(9,'Scene')).length,1);
});

test('a WAV render collects later sequences, rebases subranges and rejects truncated data', async t => {
  const {session:s,dir} = project(t,'<R.Sequence from={4}><R.Audio src="tone.wav"/></R.Sequence>',{prepare:tone});
  const outWav = path.join(dir,'mix.wav');
  const spy = path.join(dir,'mixer');
  const scene = path.join(dir,'mixer.rscene');
  fs.writeFileSync(spy,`#!/usr/bin/env node
    const fs = require('node:fs');
    const input = fs.readFileSync(0);
    fs.writeFileSync(${JSON.stringify(scene)},input);
    process.stdout.write(require('node:child_process').execFileSync(${JSON.stringify(mock)},
      process.argv.slice(2),{input}));
  `,{mode:0o755});
  const args = {session:s,comp:'Scene',outWav,bin:spy,frames:{start:5,end:8}};
  assert.equal(await renderAudioWav(args),outWav);
  assert.match(fs.readFileSync(scene,'utf8'),/CONFIG 48 32 6 3\nRENDER audio 0 0\nAUDIO_FILE 0 3 1 100 50 /);
  const original = fs.readFileSync(outWav);
  assert.equal(original.length,44+44100*4/2);
  const stub = path.join(dir,'broken');
  fs.writeFileSync(stub,'#!/bin/sh\ncat >/dev/null\nprintf RIFF\n',{mode:0o755});
  await assert.rejects(renderAudioWav({...args,bin:stub}),/WAV|truncated/i);
  assert.deepEqual(fs.readFileSync(outWav),original);
});

test('renderVideo carries audio that first mounts in a later worker into an exact AAC subrange', async t => {
  const {session:s,dir} = project(t,'<R.Sequence from={6}><R.Audio src="tone.wav"/></R.Sequence>',{prepare:tone});
  const out = path.join(dir,'clip.mp4');
  const result = await renderVideo({session:s,comp:'Scene',out,bin:mock,frames:{start:2,end:11},concurrency:3});
  assert.equal(result.audio,true);
  const {streams} = JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-of','json',out]));
  assert.equal(streams.find(s=>s.codec_type==='video').nb_frames,'9');
  const a = streams.find(s=>s.codec_type==='audio');
  assert.equal(a.codec_name,'aac');
  assert.ok(Math.abs(Number(a.duration)-1.5)<0.03);
});

test('real PCM samples follow nested speed changes and stay identical across worker cuts', async t => {
  const {session:s} = project(t,`<R.Sequence playbackRate={2}>
    <R.Audio src="tone.wav" playbackRate={f=>f<2?0.5:1} />
  </R.Sequence>`, {prepare:tone});
  const build = async (start,end) => (await s.buildFrameRsceneAsync('Scene',{start,end})).audioOps;
  const read = ops => Buffer.concat(ops.map(op=>{
    const from = 44+op.trim*7350*4;
    return fs.readFileSync(op.path).subarray(from,from+op.dur*7350*4);
  }));
  const all = read(await build(0,3));
  const split = Buffer.concat([read(await build(0,2)),read(await build(2,3))]);
  assert.equal(all.length,3*7350*4);
  assert.ok(all.equals(split));
  const source = fs.readFileSync(s.assets.resolveAudio('tone.wav').path).subarray(44);
  for (let i=0; i<3*7350; i+=17) {
    const src = i<7350 ? i : 7350+(i-7350)*2;
    assert.equal(all.readInt16LE(i*4),source.readInt16LE(src*4),'sample '+i);
  }
});

test('a fast loop wraps inside an audio frame without leaking the trimmed tail', t => {
  const {session:s} = project(t,
    '<R.Audio src="tone.wav" trimBefore={1} durationInFrames={3} playbackRate={2} loop/>',{prepare:tone});
  const [op] = s.buildFrameRscene('Scene',{start:0,end:3}).audioOps;
  const input = fs.readFileSync(s.assets.resolveAudio('tone.wav').path);
  const output = fs.readFileSync(op.path);
  assert.equal(op.dur,3);
  for (let i=0;i<7350*3;i+=13) {
    const expected = 7350 + (i*2)%(7350*3);
    assert.equal(output.readInt16LE(44+i*4),input.readInt16LE(44+expected*4),'sample '+i);
  }
});

test('explicitly muted renders bypass unavailable assets and invalid audio cannot silently disappear', async t => {
  const {session:s} = project(t,'<R.Audio src="absent.wav"/>');
  const r = {start:0,end:3};
  assert.throws(()=>s.buildFrameRscene('Scene',r),/Audio asset not found/);
  assert.deepEqual((await s.buildFrameRsceneAsync('Scene',r,{}, {muted:true})).audioOps,[]);
});

test('missing videos fail visibly only while they are mounted', t => {
  const {session:s} = project(t,'<R.Video from={3} src="missing.mp4"/>');
  assert.equal(frameAt(s,2),null);
  assert.throws(()=>frameAt(s,3),/Video asset not found/);
});

test('local video without audio and a muted video both stay silent', t => {
  const {session:s} = project(t,'<R.Video src="clip.mkv"/>',{prepare:encode});
  const ir = s.renderSceneIR(2,'Scene');
  assert.deepEqual(ir.audioOps,[]);
  assert.deepEqual(ir.warnings,[]);
});
