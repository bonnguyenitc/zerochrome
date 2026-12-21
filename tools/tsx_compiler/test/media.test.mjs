import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {createSession} from '../src/compiler.mjs';
import {renderVideo, renderAudioWav} from '../src/render.mjs';
import {encodeQoiRgba,nativeImageBytes} from '../src/assets.mjs';
import {fileURLToPath} from 'node:url';

function project(t, jsx, {fps = 6, duration = 24, imports = '', prepare} = {}) {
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
      width={48} height={32} durationInFrames={${duration}} fps={${fps}}/>;`);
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
  // An odd frequency makes a wrong half-second loop audibly out of phase.
  ffmpeg(dir,['-f','lavfi','-i','sine=frequency=439:duration=1','-ar','44100','-ac','2','tone.wav']);
}
const tracks = ops => ops.map(({start,dur,trim,volume})=>[start,dur,trim,volume]);
const mock = fileURLToPath(new URL('../../../tests/p0/scripts/mock-remotion-rattle', import.meta.url));

test('native batches count repeated textures, bound workers, and preserve audio, frames and posters',async t=>{
  const plane=encodeQoiRgba(48,32,Buffer.alloc(48*32*4,255));
  const {dir,session}=project(t,`<R.Img src="plane.qoi" style={{width:48,height:32}}/>
    <R.Img src="plane.qoi" style={{width:48,height:32}}/>
    <R.Sequence from={4}><R.Audio src="tone.wav"/></R.Sequence>
    {R.useCurrentFrame()===7 ? <R.Artifact filename="poster.png" content={R.Artifact.Thumbnail}/> : null}`,
    {prepare(dir){tone(dir);fs.writeFileSync(path.join(dir,'plane.qoi'),plane);}});
  const bytesPerFrame=2*(plane.length+48*32*4);
  assert.equal(nativeImageBytes(session.renderSceneIR(2,'Scene').ops,new Map()),bytesPerFrame);
  const trace=path.join(dir,'workers.log');
  const bin=path.join(dir,'worker');
  fs.writeFileSync(bin,`#!/usr/bin/env node
    const fs=require('node:fs');
    const input=fs.readFileSync(0,'utf8');
    const log=msg=>fs.appendFileSync(${JSON.stringify(trace)},msg+'\\n');
    if (input.includes('RENDER audio')) {
      log('audio '+input.split('AUDIO_FILE ').slice(1).map(s=>s.split(' ').slice(0,3).join(' ')).join(','));
      process.stdout.write(require('node:child_process').execFileSync(${JSON.stringify(mock)},process.argv.slice(2),{input}));
    } else {
      const [,start,end]=input.match(/RENDER raw ([0-9]+) ([0-9]+)/);
      log('start '+start+' '+end);
      setTimeout(()=>{
        for(let f=Number(start);f<Number(end);f++) process.stdout.write(Buffer.alloc(48*32*3,f*20));
        log('end '+start);
      },40);
    }
  `,{mode:0o755});
  const out=path.join(dir,'batched.mp4');
  const result=await renderVideo({session,comp:'Scene',out,bin,frames:{start:1,end:11},
    imageBudgetBytes:4*bytesPerFrame,concurrency:2});
  assert.equal(result.frames,10);
  assert.equal(result.audio,true);
  const lines=fs.readFileSync(trace,'utf8').trim().split('\n');
  let active=0;
  const ranges=[];
  for(const line of lines){
    const [event,start,end]=line.split(' ');
    if(event==='start'){
      active++;
      ranges.push([Number(start),Number(end)]);
    }
    if(event==='end') active--;
    assert.ok(active>=0 && active<=2,'worker count '+active);
  }
  assert.equal(active,0);
  assert.deepEqual(ranges.sort((a,b)=>a[0]-b[0]),[[1,3],[3,5],[5,7],[7,9],[9,11]]);
  // The delayed, one-second WAV spans three worker boundaries at 6 fps.
  assert.deepEqual(lines.filter(l=>l.startsWith('audio')),['audio 3 6 0']);
  const rgb=file=>execFileSync('ffmpeg',['-v','error','-i',file,'-pix_fmt','rgb24','-f','rawvideo','-']);
  assert.deepEqual(rgb(path.join(result.artifactsDir,'poster.png')),Buffer.alloc(48*32*3,140));
  const frames=rgb(out);
  for(let i=0;i<10;i++) assert.ok(Math.abs(frames[i*48*32*3]-(i+1)*20)<=3,'frame '+i);
});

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
  assert.deepEqual(got.filter(a=>a[1]!==2),[[0,5,0,100]]);
  assert.equal(built.text.match(/AUDIO_FILE /g).length,3);
  const input = fs.readFileSync(s.assets.resolveAudio('tone.wav').path);
  const output = fs.readFileSync(built.audioOps.find(o=>o.dur===5).path);
  for (let i=0;i<5*7350;i+=17) {
    const original = input.readInt16LE(44+(7350+i%(2*7350))*4);
    const gain = Math.floor(i/7350)%2 ? 0.5 : 1;
    assert.equal(output.readInt16LE(44+i*4),Math.round(original*gain)||0);
  }
  assert.deepEqual(built.warnings,[]);
});

test('fades with silent frames use one bounded track and preserve silence', t => {
  const {session:s} = project(t,'<R.Audio src="tone.wav" volume={f=>f%3 ? f/24 : 0}/>',{prepare:tone,fps:24});
  const built = s.buildFrameRscene('Scene',{start:0,end:24});
  assert.equal(built.text.match(/AUDIO_FILE /g).length,1);
  assert.deepEqual(tracks(built.audioOps),[[1,23,0,100]]);
  const output = fs.readFileSync(built.audioOps[0].path).subarray(44);
  const bytes = 1837*4;
  assert.equal(output.length,23*bytes);
  for (let i=1;i<24;i++) assert.equal(output.subarray((i-1)*bytes,i*bytes).some(Boolean),i%3!==0);
});

test('a minute of frame-varying gain emits only one WAV reference', t => {
  const {session:s} = project(t,'<R.Audio src="minute.wav" volume={f=>f%2 ? 0.5 : 1}/>',{
    duration:1800,fps:30,prepare(dir) {
      ffmpeg(dir,['-f','lavfi','-i','sine=frequency=440:duration=60','-ac','2','minute.wav']);
    },
  });
  const scene = s.buildFrameRscene('Scene',{start:0,end:1800});
  assert.deepEqual(tracks(scene.audioOps),[[0,1800,0,100]]);
  assert.equal(scene.text.match(/AUDIO_FILE /g).length,1);
  assert.equal(fs.statSync(scene.audioOps[0].path).size,44+60*44100*4);
});

test('normalization strips metadata from tagged WAV files', t => {
  const {session:s} = project(t,'<R.Audio src="tagged.wav"/>',{prepare(dir) {
    tone(dir);
    ffmpeg(dir,['-i','tone.wav','-metadata','title=Example','-metadata','artist=Signer','tagged.wav']);
  }});
  const [op] = s.renderSceneIR(0,'Scene').audioOps;
  assert.equal(fs.readFileSync(op.path).toString('ascii',36,40),'data');
});

test('embedded audio keeps its offset relative to the first picture', t => {
  for (const [v,a] of [[0,0.25],[0.5,0.75],[0.25,0]]) {
    const {session:s} = project(t,'<R.Video src="av.mkv"/>',{prepare(dir) {
      tone(dir);
      ffmpeg(dir,['-itsoffset',String(v),'-framerate','6','-i','frames/%04d.ppm',
        '-itsoffset',String(a),'-i','tone.wav','-map','0:v:0','-map','1:a:0','-c:v','ffv1','-c:a','pcm_s16le','av.mkv']);
    }});
    const [op] = s.buildFrameRscene('Scene',{start:0,end:9}).audioOps;
    const wav = fs.readFileSync(op.path).subarray(44);
    assert.ok(op.dur<=6,'audio must stop with the video');
    if (v<a) {
      assert.ok(!wav.subarray(0,11020*4).some(Boolean),'expected leading silence');
      assert.ok(wav.subarray(11030*4,11070*4).some(Boolean),'expected delayed samples');
    } else {
      assert.ok(wav.subarray(0,40*4).some(Boolean));
      assert.ok(wav.length<44100*4,'the portion before the video origin must be trimmed');
    }
  }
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

test('a 24 fps gain curve is baked once across worker boundaries', async t => {
  const {session:s,dir} = project(t,'<R.Audio src="tone.wav" volume={f=>f/24}/>',{prepare:tone,fps:24});
  const reference = s.buildFrameRscene('Scene',{start:2,end:22}).audioOps;
  const mixed = [];
  const session = {...s,irToRscene(ir,options) {
    if (ir.audioOps) mixed.push(ir.audioOps);
    return s.irToRscene(ir,options);
  }};
  for (const concurrency of [1,4]) {
    await renderVideo({session,comp:'Scene',out:path.join(dir,'video'+concurrency+'.mp4'),bin:mock,
      frames:{start:2,end:22},concurrency,sceneOut:concurrency===4 ? path.join(dir,'saved.rscene') : undefined});
  }
  assert.equal(reference.length,1);
  assert.deepEqual(mixed,[[{...reference[0],start:0}],[{...reference[0],start:0}]]);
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

test('enclosing Loop, looping Sequence and final pass split audio at the sample boundary', t => {
  for (const kind of ['Loop','Sequence']) {
    const {session:s} = project(t,`<R.Sequence playbackRate={2}>
      <R.${kind} durationInFrames={3} ${kind==='Loop'?'times={3}':'loop'}>
        <R.Audio src="tone.wav"/>
      </R.${kind}>
    </R.Sequence>`,{prepare:tone});
    const input = fs.readFileSync(s.assets.resolveAudio('tone.wav').path);
    const [op] = s.buildFrameRscene('Scene',{start:0,end:5}).audioOps;
    const output = fs.readFileSync(op.path);
    for (let i=0;i<7350*5;i+=7) {
      const expected = kind==='Loop' && i*2>=7350*9 ? 0 : input.readInt16LE(44+(i*2%(7350*3))*4);
      assert.equal(output.readInt16LE(44+i*4),expected,kind+' at sample '+i);
    }
  }
});

test('a playback callback inside a fast parent uses both rates within one frame', t => {
  const {session:s} = project(t,`<R.Sequence playbackRate={2}>
    <R.Audio src="tone.wav" playbackRate={f=>f===0?1:2}/>
  </R.Sequence>`,{prepare:tone});
  const input = fs.readFileSync(s.assets.resolveAudio('tone.wav').path);
  const [op] = s.buildFrameRscene('Scene',{start:0,end:1}).audioOps;
  const output = fs.readFileSync(op.path);
  for (let i=0;i<7350;i+=5) {
    const sample = i<3675 ? i*2 : 7350+(i-3675)*4;
    assert.equal(output.readInt16LE(44+i*4),input.readInt16LE(44+sample*4),'sample '+i);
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
