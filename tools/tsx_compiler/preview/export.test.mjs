import assert from 'node:assert/strict';
import {execFileSync,spawnSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import renderer from '../../../packages/renderer/index.js';
import formats from '../../../packages/renderer/preview_formats.js';
import {createSession} from '../src/compiler.mjs';
import {renderPreview} from './render.mjs';
import {canvasBinding} from './binding.mjs';

const command=fileURLToPath(new URL('../../../packages/cli/bin/remotion-rattle',import.meta.url));
const engine='skia-preview';
const ffmpeg=(...args)=>execFileSync('ffmpeg',['-nostdin','-v','error',...args]);
const streams=file=>JSON.parse(execFileSync('ffprobe',['-v','error','-count_frames','-show_streams','-of','json',file])).streams;
const encoders=formats.availableEncoders();
const applePlayback=process.env.ZEROCHROME_CHECK_MACOS==='1';
const swift=fileURLToPath(new URL('../scripts/check-macos.swift',import.meta.url));
if (applePlayback && process.platform!=='darwin') throw new Error('check:mac requires macOS and the Xcode Command Line Tools');
if (applePlayback && !encoders.has('libx264')) throw new Error('check:mac requires FFmpeg with libx264');

function checkApple(t,...files) {
  const message=execFileSync('xcrun',['swift',swift,...files],{encoding:'utf8',timeout:90000});
  for (const line of message.trim().split('\n')) t.diagnostic(line);
}

function fixture(t) {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'zc-formats-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const input=path.join(dir,'My Film.tsx');
  ffmpeg('-f','lavfi','-i','sine=frequency=467:duration=1','-ac','2',path.join(dir,'tone.wav'));
  fs.writeFileSync(input,`import React from 'react';
    import {AbsoluteFill,Artifact,Audio,Composition,useCurrentFrame} from 'remotion';
    const Scene=()=>{
      const f=useCurrentFrame();
      return <AbsoluteFill style={{backgroundColor:f<6?'#dd2014':'#1024eb'}}>
        <Audio src="tone.wav"/>
        {f===6 && <Artifact filename="still.png" content={Artifact.Thumbnail}/>}
      </AbsoluteFill>;
    };
    export const Root=()=> <Composition id="Film" width={160} height={96} fps={24} durationInFrames={16} component={Scene}/>;`);
  const session=createSession(input,{ttf:false,cacheDir:path.join(dir,'cache')});
  const preview=(name,options)=>renderPreview({session,comp:session.getComposition('Film'),out:path.join(dir,name),
    start:2,end:10,scale:0.75,...options});
  const cli=(task,out,...args)=>spawnSync(process.platform==='win32'?'python':'python3',
    [command,task,input,out,'--comp','Film',...args],{cwd:dir,encoding:'utf8',
      env:{...process.env,REMOTION_RATTLE_BIN:path.join(dir,'missing-native-engine')}});
  return {dir,preview,cli,job:{engine,input,compositionId:'Film'}};
}

const codecs=[
  ['h264','mp4','h264','aac','libx264'],
  ['h265','mp4','hevc','aac','libx265'],
  ['vp8','webm','vp8','opus','libvpx'],
  ['vp9','webm','vp9','opus','libvpx-vp9'],
  ['av1','mp4','av1','aac','libsvtav1','libaom-av1'],
  ['prores','mov','prores','pcm_s16le','prores_ks'],
];
for (const [codec,ext,name,audio,...libraries] of codecs) {
  test(codec+' keeps scaled frames in sequence with audible stereo sound',async t=>{
    if (!libraries.some(lib=>encoders.has(lib))) return t.skip('FFmpeg lacks '+libraries.join(' or '));
    const {preview}=fixture(t);
    const res=await preview('movie.'+ext,{codec});
    assert.deepEqual([res.codec,res.frames,res.audio,res.width,res.height],[codec,8,true,120,72]);
    const [video,sound]=streams(res.out);
    assert.deepEqual([video.codec_name,video.width,video.height,+video.nb_read_frames],[name,120,72,8]);
    assert.equal(video.pix_fmt,codec==='prores'?'yuv422p10le':'yuv420p');
    if (codec==='h265') assert.equal(video.codec_tag_string,'hvc1');
    if (codec==='prores') assert.equal(video.profile,'HQ');
    assert.deepEqual([sound.codec_name,sound.channels],[audio,2]);
    const pixels=ffmpeg('-i',res.out,'-map','0:v','-pix_fmt','rgb24','-f','rawvideo','-');
    const size=120*72*3;
    assert.equal(pixels.length,size*8);
    for (let i=0;i<8;i++) {
      const [red,,blue]=pixels.subarray(i*size+360,i*size+363);
      assert.ok(i<4 ? red-blue>120 : blue-red>120,'wrong color at frame '+(i+2));
    }
    const pcm=ffmpeg('-i',res.out,'-map','0:a','-ar','44100','-ac','1','-f','s16le','-');
    assert.ok(Math.abs(pcm.length/2-14700)<1100);
    assert.ok(Array.from(new Int16Array(pcm.buffer,pcm.byteOffset,pcm.length/2)).some(x=>Math.abs(x)>1000));
    assert.equal(streams(path.join(res.artifactsDir,'still.png'))[0].width,160);
    if (applePlayback && ['h264','h265','prores'].includes(codec)) {
      checkApple(t,res.out);
    }
  });
}

test('WebM track metadata is stable across repeat exports with and without audio',async t=>{
  const {preview}=fixture(t);
  for (const muted of [false,true]) {
    const a=await preview('one.webm',{muted});
    const b=await preview('two.webm',{muted});
    assert.equal(a.audio,!muted);
    assert.ok(fs.readFileSync(a.out).equals(fs.readFileSync(b.out)),'WebM changed with muted='+muted);
  }
});

test('Skia stills decode at the requested scale and keep full-size artifacts without an FFmpeg image encoder',async t=>{
  const {job,dir}=fixture(t);
  const {loadImage,createCanvas}=canvasBinding();
  const stills=[];
  for (const imageFormat of ['png','jpeg','webp']) {
    const result=await renderer.renderStill({...job,frame:6,imageFormat,scale:0.5,
      ...(imageFormat==='png'?{}:{quality:95})});
    const image=await loadImage(result.data);
    assert.deepEqual([result.imageFormat,result.width,result.height,image.width,image.height],[imageFormat,80,48,80,48]);
    const ctx=createCanvas(80,48).getContext('2d');
    ctx.drawImage(image,0,0);
    const rgba=ctx.getImageData(40,24,1,1).data;
    [16,36,235,255].forEach((value,i)=>assert.ok(Math.abs(rgba[i]-value)<8));
    assert.equal((await loadImage(result.artifacts[0].content)).width,160);
    if (applePlayback) {
      const file=path.join(dir,'frame.'+imageFormat);
      fs.writeFileSync(file,result.data);
      stills.push(file);
    }
  }
  if (applePlayback) checkApple(t,...stills);
});

test('both CLI paths infer output formats outside the checkout and reject conflicting options',t=>{
  const {dir,cli}=fixture(t);
  const webp=cli('still','scene.webp','--engine',engine,'--frame','6','--scale','0.5','--quality','88');
  assert.equal(webp.status,0,webp.stderr);
  assert.match(webp.stdout,/engine=skia-preview/);
  const p=cli('preview','reference.webp','--frame','6','--scale','0.5','--quality','88');
  assert.equal(p.status,0,p.stderr);
  assert.equal(JSON.parse(p.stdout).imageFormat,'webp');
  const read=file=>fs.readFileSync(path.join(dir,file));
  assert.deepEqual(read('scene.webp'),read('reference.webp'));
  const video=cli('render','film.webm','--engine',engine,'--frames','2-10','--scale','0.5','--pixel-format','yuv444p','--crf','25','--muted');
  assert.equal(video.status,0,video.stderr);
  const [stream,sound]=streams(path.join(dir,'film.webm'));
  assert.deepEqual([stream.codec_name,+stream.nb_read_frames,stream.width,stream.pix_fmt,sound],['vp9',8,80,'yuv444p',undefined]);
  const saved=read('film.webm');
  for (const flags of [['--codec','h264'],['--gpu'],['--backend','auto'],['--o3'],['--concurrency','0'],['--scale','nan']]) {
    assert.notEqual(cli('render','film.webm','--engine',engine,...flags).status,0,flags.join(' '));
    assert.deepEqual(read('film.webm'),saved);
  }
});

test('the SDK scales sequences and stitching infers the actual PNG dimensions for each codec',async t=>{
  const {dir,job}=fixture(t);
  const batch=await renderer.renderFrames({...job,frameRange:[2,10],scale:2,outputDir:path.join(dir,'frames')});
  assert.deepEqual([batch.width,batch.height,batch.frames.length],[320,192,8]);
  assert.equal(streams(batch.frames[0])[0].width,320);
  assert.equal(streams(path.join(batch.artifactsDir,'still.png'))[0].width,160);
  for (const [codec,ext,name,,...libraries] of codecs) {
    if (!libraries.some(lib=>encoders.has(lib))) continue;
    const output=path.join(dir,'stitch-'+codec+'.'+ext);
    const clip=await renderer.stitchFramesToVideo({framesDir:batch.outputDir,output,fps:batch.fps,scale:0.5,codec});
    assert.deepEqual([clip.codec,clip.frames,clip.width,clip.height],[codec,8,160,96]);
    const [video,audio]=streams(output);
    assert.deepEqual([video.codec_name,+video.nb_read_frames,video.width,video.height,audio],[name,8,160,96,undefined]);
    if (ext==='webm') {
      const original=fs.readFileSync(output);
      await renderer.stitchFramesToVideo({framesDir:batch.outputDir,output,fps:batch.fps,scale:0.5,codec});
      assert.ok(original.equals(fs.readFileSync(output)),'stitched '+codec+' changed on repeat');
    }
  }
});

test('odd scaled sizes keep their exact dimensions and respect codec-specific chroma limits',async t=>{
  const {preview}=fixture(t);
  const opts={scale:1.00625,muted:true};
  const video=await preview('odd.mp4',opts);
  assert.deepEqual([video.width,video.height,video.pixelFormat],[161,97,'yuv444p']);
  await assert.rejects(preview('odd.mp4',{...opts,pixelFormat:'yuv420p'}),/even/);
  if (encoders.has('libvpx')) {
    const vp8=await preview('odd.webm',{...opts,codec:'vp8'});
    assert.deepEqual([vp8.width,vp8.height,vp8.pixelFormat],[161,97,'yuv420p']);
  }
});

test('ProRes 4444 accepts ten-bit input planes and reports the decoded format',async t=>{
  if (!encoders.has('prores_ks')) return t.skip('FFmpeg lacks prores_ks');
  const {preview}=fixture(t);
  for (const pixelFormat of ['yuv444p10le','yuva444p10le']) {
    const clip=await preview('movie.mov',{pixelFormat,muted:true});
    const [video]=streams(clip.out);
    assert.equal(video.profile,'4444');
    assert.equal(clip.pixelFormat,video.pix_fmt);
    assert.ok([pixelFormat,pixelFormat.replace('10le','12le')].includes(clip.pixelFormat));
  }
});

test('invalid formats and sizes preserve old exports without leaving stages',async t=>{
  const {preview,job,dir}=fixture(t);
  const output=path.join(dir,'movie.mp4');
  fs.writeFileSync(output,'old');
  for (const [options,error] of [
    [{codec:'vp8'},/webm/],[{codec:'vp10'},/codec/],[{crf:55},/crf/],
    [{pixelFormat:'rgb24'},/pixelFormat/],[{quality:90},/quality/],[{scale:99999},/dimensions/],
  ]) await assert.rejects(preview('movie.mp4',options),error);
  await assert.rejects(preview('movie.mov',{crf:10}),/ProRes/);
  await assert.rejects(preview('movie.webm',{codec:'vp8',crf:3}),/crf/);
  await assert.rejects(renderer.renderMedia({...job,output,scale:NaN}),/scale/);
  await assert.rejects(renderer.renderStill({...job,output,imageFormat:'webp'}),/webp/);
  await assert.rejects(renderer.renderStill({...job,imageFormat:'webp',quality:NaN}),/quality/);
  assert.equal(fs.readFileSync(output,'utf8'),'old');
  assert.deepEqual(fs.readdirSync(dir).filter(f=>f.startsWith('.zerochrome-')),[]);
});
