import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {createSession} from '../src/compiler.mjs';
import {animatedImageIndex} from '../src/media.mjs';

function fixture(t, markup, format = 'apng') {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'zc-images-'));
  t.after(() => fs.rmSync(dir, {recursive:true, force:true}));
  const input = Buffer.from([[255,0,0,255],[0,255,0,128],[0,0,255,0]]
    .flatMap(color => Array.from({length:8},()=>color).flat()));
  if (format==='webp' || format==='avif') {
    fs.copyFileSync(new URL('./fixtures/timing.'+format,import.meta.url),path.join(dir,'sample.'+format));
  } else {
    const opts = {
      png:['-frames:v','1'], apng:['-plays','0','-f','apng'],
      webm:['-vf','format=yuva420p','-c:v','libvpx-vp9','-lossless','1'],
    }[format] ?? [];
    execFileSync('ffmpeg',['-v','error','-nostdin','-f','rawvideo','-pix_fmt','rgba','-s','4x2',
      '-r','5','-i','pipe:0',...opts,'sample.'+format],{cwd:dir,input});
  }
  const entry = path.join(dir,'Image.tsx');
  fs.writeFileSync(entry,`import React from 'react';
    import {Composition, AnimatedImage, CanvasImage, OffthreadVideo, Sequence, getInputProps} from 'remotion';
    const Frame = () => ${markup};
    export const Root = () => <Composition id="Frame" component={Frame} width={80}
      height={60} durationInFrames={30} fps={10}/>;`);
  const session = createSession(entry,{ttf:false,cacheDir:path.join(dir,'cache')});
  return (frame,props={})=>session.renderSceneIR(frame,'Frame',props).ops;
}
const image = ops => ops.find(o=>o.type==='img' || o.type==='imgmask' || o.type==='sprite');
const index = ops => image(ops) ? Number(path.basename(image(ops).path,'.qoi')) : null;
function rgba(op) {
  assert.equal(path.extname(op.path),'.qoi');
  return execFileSync('ffmpeg',['-v','error','-nostdin','-i',op.path,'-f','rawvideo','-pix_fmt','rgba','pipe:1']);
}

// Exercise Remotion's real frame selector. Only the browser's WebCodecs
// decoder is replaced, with the known timestamps of our generated fixture.
async function referenceFrames(t, durations, behavior, count) {
  const require = createRequire(import.meta.url);
  const root = path.join(path.dirname(require.resolve('remotion')),'animated-image');
  const {decodeImage} = require(path.join(root,'decode-image.js'));
  const factory = require(path.join(root,'create-image-decoder.js'));
  const decoder = {
    async decode({frameIndex:i}) {
      const timestamp = durations.slice(0,i).reduce((a,b)=>a+b,0)*1000;
      return {image:{timestamp,duration:durations[i]*1000,close(){}}};
    },
    close(){},
  };
  const fake = t.mock.method(factory,'createImageDecoder',async()=>({
    decoder, selectedTrack:{frameCount:durations.length},
  }));
  try {
    const upstream = await decodeImage({currentTime:0,initialLoopBehavior:behavior});
    const expected = [];
    for (let i=0;i<count;i++) {
      expected.push((await upstream.getFrame(i/10,behavior))?.frameIndex ?? null);
    }
    upstream.close();
    return expected;
  } finally {
    fake.mock.restore();
  }
}

test('AnimatedImage follows Remotion APNG selection, preserves alpha and loops naturally', async t => {
  const frame = fixture(t,'<AnimatedImage src="sample.apng"/>');
  assert.deepEqual(Array.from({length:18},(_,i)=>index(frame(i))),await referenceFrames(t,[200,200,200],'loop',18));
  const first = image(frame(0));
  assert.deepEqual([first.w,first.h],[4,2]);
  assert.deepEqual([...rgba(first).subarray(0,4)],[255,0,0,255]);
  assert.deepEqual([...rgba(image(frame(2))).subarray(0,4)],[0,255,0,128]);
  assert.equal(rgba(image(frame(4)))[3],0);
});

test('GIF pause and clear retain layout until the explicit sequence ends', t => {
  const frame = fixture(t,`<div><AnimatedImage src="sample.gif" from={2} durationInFrames={10}
    width={12} height={8} {...getInputProps()}/><div style={{width:10,height:4,backgroundColor:'#770000'}}/></div>`,'gif');
  assert.equal(index(frame(1)),null);
  assert.equal(index(frame(2)),0);
  assert.equal(index(frame(8)),0);
  assert.equal(index(frame(8,{loopBehavior:'pause-after-finish'})),2);
  assert.equal(index(frame(8,{loopBehavior:'clear-after-finish'})),2);
  const cleared = frame(9,{loopBehavior:'clear-after-finish'});
  assert.equal(index(cleared),null);
  const y = ops => ops.find(o=>o.color?.[0]===119).y;
  assert.equal(y(cleared),8);
  assert.equal(y(frame(12)),0);
});

test('image timing composes with nested sequences, trims, freeze and speed', t => {
  const frame = fixture(t,`<Sequence from={1} layout="none"><AnimatedImage src="sample.apng"
    from={1} durationInFrames={4} trimBefore={1} playbackRate={2} {...getInputProps()}/></Sequence>`);
  assert.deepEqual([1,2,3,4].map(f=>index(frame(f))),[null,1,1,null]);
  assert.equal(index(frame(4,{loop:true})),1);
  assert.equal(index(frame(2,{freeze:4})),2);
  assert.equal(index(frame(3,{hidden:true})),null);
});

test('a trimmed loop without an explicit duration repeats the remaining animation', t => {
  const frame = fixture(t,'<AnimatedImage src="sample.apng" loop trimBefore={2} {...getInputProps()}/>');
  assert.deepEqual([0,2,4,6,8,10].map(i=>index(frame(i))),[1,2,1,2,1,2]);
  assert.deepEqual([0,1,2,3].map(i=>index(frame(i,{playbackRate:2}))),[1,2,1,2]);
  assert.equal(index(frame(3,{freeze:0})),0);
  assert.throws(()=>frame(3,{trimBefore:6}),/trimBefore/);
});

test('a fractional loop period never flashes the trimmed opening at faster playback', () => {
  const image = {seconds:0.25,times:[0,0.1,0.2]};
  const loop = {trimBefore:3, playbackRate:1.5};
  for (const rate of [1.5,()=>1.5]) {
    const indices = Array.from({length:10},(_,i)=>
      animatedImageIndex(image,i,30,'loop',{...loop,playbackRate:rate}));
    assert.equal(indices[3],1);
    assert.ok(!indices.includes(0));
  }
});

test('canvas failures call onError only when mounted and propagate unhandled errors', t => {
  for (const tag of ['CanvasImage','AnimatedImage']) {
    const frame = fixture(t,`<${tag} from={2} src="absent.png" width={8} height={4} {...getInputProps()}/>`);
    const errors = [];
    const onError = error=>errors.push(error);
    assert.equal(image(frame(0,{onError})),undefined);
    assert.equal(errors.length,0);
    assert.equal(image(frame(2,{onError})),undefined);
    assert.equal(errors.length,1);
    assert.match(errors[0].message,/absent.png/);
    assert.throws(()=>frame(2),/absent.png/);
    assert.throws(()=>frame(2,{onError:()=>{throw new Error('user handler');}}),/user handler/);
  }
});

test('CanvasImage fit modes use separate caches and transparent contain padding', t => {
  const frame = fixture(t,'<CanvasImage src="sample.png" width={8} height={8} {...getInputProps()}/>','png');
  const contain = image(frame(0,{fit:'contain'}));
  const cover = image(frame(0,{fit:'cover'}));
  const fill = image(frame(0));
  assert.equal(new Set([contain.path,cover.path,fill.path]).size,3);
  assert.deepEqual([contain.w,contain.h],[8,8]);
  const pixels = rgba(contain);
  assert.equal(pixels.length,8*8*4);
  assert.equal(pixels[3],0);
  assert.equal(pixels[8*2*4+3],255);
  assert.equal(pixels.at(-1),0);
  assert.equal(rgba(cover)[3],255);
  assert.equal(rgba(fill)[3],255);
  assert.equal(image(frame(2,{fit:'contain'})).path,contain.path);
});

test('transparent video keeps alpha and uses its own decode cache', t => {
  const frame = fixture(t,'<OffthreadVideo src="sample.apng" muted {...getInputProps()}/>');
  assert.equal(path.extname(image(frame(2)).path),'.ppm');
  assert.deepEqual([...rgba(image(frame(2,{transparent:true}))).subarray(0,4)],[0,255,0,128]);
});

test('a transparent VP9 WebM uses the alpha plane', t => {
  const codecs = execFileSync('ffmpeg',['-hide_banner','-codecs'],{encoding:'utf8'});
  if (!codecs.includes('libvpx-vp9')) return t.skip('libvpx-vp9 unavailable');
  const frame = fixture(t,'<OffthreadVideo src="sample.webm" muted transparent/>','webm');
  assert.equal(rgba(image(frame(0)))[3],255);
  assert.ok(Math.abs(rgba(image(frame(2)))[3]-128)<=1);
  assert.equal(rgba(image(frame(4)))[3],0);
});

// Two original 16x8 Pillow fixtures with RGBA red, green and blue frames
// lasting 100, 200 and 400 ms. No Pillow or AVIF/WebP encoder needed to test.
for (const format of ['webp','avif']) {
  test('variable frame delays and transparency in animated '+format, async t => {
    const file = new URL('./fixtures/timing.'+format,import.meta.url);
    const {streams} = JSON.parse(execFileSync('ffprobe',['-v','error','-show_entries',
      'stream=codec_name,nb_frames','-of','json',fileURLToPath(file)]));
    const available = streams.some(s=>format==='webp' ? s.codec_name==='webp_anim' : Number(s.nb_frames)===3);
    if (!available) return t.skip('This FFmpeg build lacks animated '+format+' support');
    const frame = fixture(t,'<AnimatedImage src="sample.'+format+'" {...getInputProps()}/>',format);
    for (const loopBehavior of ['loop','pause-after-finish','clear-after-finish']) {
      assert.deepEqual(Array.from({length:16},(_,i)=>index(frame(i,{loopBehavior}))),
        await referenceFrames(t,[100,200,400],loopBehavior,16),loopBehavior);
    }
    assert.equal(rgba(image(frame(1)))[3],128);
    assert.equal(rgba(image(frame(3)))[3],0);
    assert.equal(index(frame(8,{loopBehavior:'clear-after-finish'})),null);
    assert.equal(rgba(image(frame(1,{fit:'contain',width:16,height:16})))[3],0);
  });
}

test('unsupported image props and invalid dimensions fail with actionable diagnostics', t => {
  const frame = fixture(t,'<AnimatedImage src="sample.apng" {...getInputProps()}/>');
  for (const [props,error] of [[{fit:'stretch'},/fit/],[{width:-1},/width/],
    [{effects:[{}]},/effects/],[{loopBehavior:'bounce'},/loopBehavior/]]) {
    assert.throws(()=>frame(0,props),error);
  }
});
