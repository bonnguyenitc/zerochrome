import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {createSession} from '../src/compiler.mjs';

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
