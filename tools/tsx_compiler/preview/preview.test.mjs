import assert from 'node:assert/strict';
import {execFileSync,spawnSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import {createPainter} from './paint.mjs';
import {renderPreview,previewDefaults} from './render.mjs';
import {createSession} from '../src/compiler.mjs';
import {encodeQoiRgba} from '../src/assets.mjs';

const cli = fileURLToPath(new URL('../cli.mjs',import.meta.url));
function project(t,body) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'zc-preview-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const file = path.join(dir,'preview.tsx');
  fs.writeFileSync(file,`import React from 'react';
    import * as R from 'remotion';
    import {Video, Audio} from '@remotion/media';
    ${body}
    export const Root = ()=><R.Composition id="Preview" component={Scene}
      durationInFrames={12} fps={12} width={64} height={48}/>;`);
  const session = createSession(file,{ttf:false,cacheDir:path.join(dir,'cache')});
  const comp = session.getComposition('Preview');
  const preview = (filename,options)=>renderPreview({session,comp,out:path.join(dir,filename),...options});
  const args = [cli,'preview',file,'--comp','Preview','--cache-dir',path.join(dir,'cache')];
  return {dir,args,session,comp,preview};
}
const ffmpeg = args=>execFileSync('ffmpeg',['-nostdin','-v','error',...args]);

test('the preview CLI exports the selected canvas, text and bytes with a partial movie',async t=>{
  const {dir,args,preview} = project(t,`const Scene=()=>{
    const frame = R.useCurrentFrame();
    return <>
      {frame===0 ? <R.Artifact filename="intro.txt" content="intro"/> : null}
      {frame===5 ? <>
        <R.Artifact filename="poster.png" content={R.Artifact.Thumbnail}/>
        <R.Artifact filename="poster.jpg" content={R.Artifact.Thumbnail}/>
        <R.Artifact filename="poster.webp" content={R.Artifact.Thumbnail}/>
        <R.Artifact filename="meta/info.json" content={JSON.stringify({frame})}/>
        <R.Artifact filename="data.bin" content={new Uint8Array([0,42,255])}/>
      </> : null}
      <R.AbsoluteFill style={{backgroundColor:frame===5?'#e13456':'#07101c'}}/>
    </>;
  };`);
  const out = path.join(dir,'clip.mp4');
  const {artifactsDir,artifacts,frames} = JSON.parse(execFileSync(process.execPath,
    [...args,'--out',out,'--frames','3-9'],{encoding:'utf8'}));
  assert.equal(frames,6);
  assert.equal(artifacts.length,5);
  assert.ok(artifacts.every(a=>a.compositionFrame===5 && a.bytes>0 && !('content' in a)));
  assert.equal(fs.existsSync(path.join(artifactsDir,'intro.txt')),false);
  const read = filename=>fs.readFileSync(path.join(artifactsDir,filename));
  assert.deepEqual(JSON.parse(read('meta/info.json')),{frame:5});
  assert.deepEqual(read('data.bin'),Buffer.from([0,42,255]));
  assert.deepEqual(read('poster.jpg').subarray(0,2),Buffer.from([255,216]));
  assert.equal(read('poster.webp').toString('ascii',8,12),'WEBP');
  const bytes = ffmpeg(['-i',path.join(artifactsDir,'poster.png'),'-pix_fmt','rgba','-f','rawvideo','-']);
  assert.equal(bytes.length,64*48*4);
  assert.deepEqual(pixel(bytes,32,24),[225,52,86,255]);
  const still = await preview('same.png',{start:5});
  assert.deepEqual(read('poster.png'),fs.readFileSync(still.out));
  assert.deepEqual(read('poster.png'),fs.readFileSync(path.join(still.artifactsDir,'poster.png')));
});

test('duplicate filenames during streaming preserve existing outputs and remove staged files',async t=>{
  const {dir,preview} = project(t,`const Scene=()=> <R.Artifact
    filename={R.useCurrentFrame()===0?'tracks/en.vtt':'TRACKS/EN.vtt'} content="text"/>;`);
  const out = path.join(dir,'clip.mp4');
  fs.writeFileSync(out,'previous');
  await assert.rejects(preview('clip.mp4'),/Duplicate Artifact/);
  assert.equal(fs.readFileSync(out,'utf8'),'previous');
  assert.deepEqual(fs.readdirSync(dir).filter(f=>f.startsWith('.zerochrome-') || f.endsWith('.artifacts')),[]);
});
function pixel(data,x,y) {
  return Array.from(data.subarray(4*(64*y+x),4*(64*y+x)+4));
}
const solid = `const Scene=()=> <R.AbsoluteFill style={{backgroundColor:'#0c1824'}}>
  <div style={{width:16,height:16,backgroundColor:'#f53a19',position:'absolute',left:R.useCurrentFrame()*4}}/>
</R.AbsoluteFill>;`;

test('previews use host font paths and ignore unused font declarations',()=>{
  assert.equal(previewDefaults('win32').wslPaths,false);
  assert.equal(previewDefaults('darwin').fonts.sans,'/System/Library/Fonts/Supplemental/Arial.ttf');
  const paint = createPainter(64,48);
  const ir = {width:64,height:48,fonts:[{id:0,path:'/mnt/c/does-not-exist.ttf'}],
    ops:[{type:'bg',top:[12,24,36],bottom:[12,24,36]}]};
  assert.deepEqual(pixel(paint(ir).data(),0,0),[12,24,36,255]);
});

test('the CLI renders visible text with local font defaults',t=>{
  const {dir,args} = project(t,`const Scene=()=> <R.AbsoluteFill style={{backgroundColor:'#000'}}>
    <div style={{fontSize:24,color:'#fff'}}>Ab</div>
  </R.AbsoluteFill>;`);
  const out = path.join(dir,'text.png');
  execFileSync(process.execPath,[...args,'--out',out]);
  const gray = ffmpeg(['-i',out,'-pix_fmt','gray','-f','rawvideo','-']);
  assert.ok(gray.filter(n=>n>120).length>30);
});

test('CLI writes a real PNG at the requested frame with no Rattle dependency',t=>{
  const {dir,args} = project(t,solid);
  const out = path.join(dir,'still.png');
  const report = JSON.parse(execFileSync(process.execPath,[...args,'--frame','5','--out',out],
    {encoding:'utf8',env:{...process.env,REMOTION_RATTLE_BIN:'/does/not/exist'}}));
  assert.equal(report.engine,'skia-preview');
  assert.equal(report.start,5);
  const rgba = ffmpeg(['-i',out,'-pix_fmt','rgba','-f','rawvideo','-']);
  assert.equal(report.frame,5);
  assert.equal(report.isStill,false);
  assert.equal(report.attempts,1);
  assert.equal(report.barrierWaitMs,0);
  assert.equal(report.raw_pixel_format,'rgba');
  assert.equal(report.raw_sha256,createHash('sha256').update(rgba).digest('hex'));
  assert.equal(report.png_sha256,createHash('sha256').update(fs.readFileSync(out)).digest('hex'));
  assert.equal(report.png_bytes,fs.statSync(out).size);
  assert.deepEqual(pixel(rgba,0,1),[12,24,36,255]);
  assert.deepEqual(pixel(rgba,21,1),[245,58,25,255]);
  assert.equal(rgba.length,64*48*4);
});

test('the unified CLI runs from outside the repo without a native executable',t=>{
  const {dir,args} = project(t,solid);
  const command = fileURLToPath(new URL('../../../packages/cli/bin/remotion-rattle',import.meta.url));
  const input = args[2];
  const report = JSON.parse(execFileSync(process.platform==='win32'?'python':'python3',
    [command,'preview',input,'my preview.png','--composition','Preview','--frame','3','--cache-dir','local cache'],
    {cwd:dir,encoding:'utf8',env:{...process.env,REMOTION_RATTLE_BIN:'/no/native/engine'}}));
  assert.equal(report.engine,'skia-preview');
  assert.equal(report.start,3);
  assert.ok(fs.statSync(path.join(dir,'my preview.png')).size>0);
});

test('a partial MP4 keeps frame order and delays audible samples relative to the requested start',async t=>{
  const {dir,preview} = project(t,`const Scene=()=> <R.AbsoluteFill style={{backgroundColor:'#000'}}>
    <div style={{width:12,height:48,backgroundColor:'#fff',position:'absolute',left:R.useCurrentFrame()*4}}/>
    <Audio src="tone.wav" from={5} durationInFrames={3} volume={f=>f===1?0.5:1}/>
    <Audio src="tone.wav" from={6} durationInFrames={1} volume={0.25}/>
  </R.AbsoluteFill>;`);
  ffmpeg(['-f','lavfi','-i','sine=frequency=440:duration=1','-ar','44100','-ac','2',path.join(dir,'tone.wav')]);
  const report = await preview('test.mp4',{start:2,end:11});
  assert.equal(report.frames,9);
  assert.equal(report.audio,true);
  const gray = ffmpeg(['-i',report.out,'-map','0:v','-pix_fmt','gray','-f','rawvideo','-']);
  assert.equal(gray.length,9*64*48);
  for (let f=0;f<9;f++) {
    const first = gray.subarray(f*64*48+640,f*64*48+704).findIndex(v=>v>128);
    assert.equal(first,(f+2)*4);
  }
  const samples = ffmpeg(['-i',report.out,'-map','0:a','-ar','44100','-ac','1','-f','s16le','-']);
  const energy = frame=>{
    let sum = 0;
    for (let i=600;i<3000;i++) sum += Math.abs(samples.readInt16LE(2*(frame*3675+i)));
    return sum/2400;
  };
  for (const frame of [0,1,2,6,7,8]) assert.ok(energy(frame)<20,'silence at '+frame);
  for (const frame of [3,4,5]) assert.ok(energy(frame)>500,'tone at '+frame);
  const ratio = energy(4)/energy(3);
  // The second tone starts one frame later. At 440 Hz and 12 fps the
  // amplitudes partially cancel because the sources are out of phase.
  const phase = 2*Math.PI*440/12;
  const expected = Math.sqrt(0.5**2+0.25**2+2*0.5*0.25*Math.cos(phase));
  assert.ok(Math.abs(ratio-expected)<0.04,'mixed amplitude ratio '+ratio);
});

test('muted WebM preview decodes different video frames and overlays transparent pictures',async t=>{
  const {dir,preview} = project(t,`const Scene=()=> <R.AbsoluteFill>
    <Video src="colors.mkv" />
    <R.Img src="panel.qoi" style={{position:'absolute',left:0,top:0,width:16,height:16}}/>
  </R.AbsoluteFill>;`);
  const normalized = ['red','blue'].flatMap(c=>['-f','lavfi','-i','color='+c+':size=64x48:rate=12:duration=0.5']);
  ffmpeg([...normalized,'-filter_complex','[0:v][1:v]concat=n=2:v=1:a=0','-c:v','ffv1',path.join(dir,'colors.mkv')]);
  fs.writeFileSync(path.join(dir,'panel.qoi'),encodeQoiRgba(1,1,Buffer.from([0,255,0,128])));
  const report = await preview('test.webm',{start:5,end:7,muted:true});
  assert.equal(report.audio,false);
  const data = ffmpeg(['-i',report.out,'-pix_fmt','rgba','-f','rawvideo','-']);
  assert.equal(data.length,2*64*48*4);
  const second = data.subarray(64*48*4);
  assert.ok(pixel(data,30,20)[0]>225);
  assert.ok(pixel(second,30,20)[2]>225);
  for (const page of [data,second]) assert.ok(Math.abs(pixel(page,6,8)[1]-128)<12);
});

test('clip replacement and restoration work across layers and frames',()=>{
  const paint = createPainter(64,48);
  const bg = {type:'bg',top:[20,0,0],bottom:[20,0,0]};
  const rect = {type:'rect',x:0,y:0,w:64,h:48,radius:0,color:[0,40,0,255]};
  const clip = {type:'clip',x:1,y:1,w:10,h:46};
  const ir = {width:64,height:48,ops:[bg,clip,rect,{...clip,x:16},{...rect,color:[0,0,80,255]}]};
  const data = paint(ir).data();
  assert.deepEqual(pixel(data,4,4),[0,40,0,255]);
  assert.deepEqual(pixel(data,17,4),[0,0,80,255]);
  assert.deepEqual(pixel(data,50,4),[20,0,0,255]);
  assert.deepEqual(pixel(paint({...ir,ops:[rect]}).data(),50,4),[0,40,0,255]);
  assert.throws(()=>paint({...ir,ops:[{type:'mesh3d'}]}),/native renderer/);
});

test('a failure after encoding starts or an invalid range preserves the old file',async t=>{
  const {dir,args,preview} = project(t,`const Scene=()=> {
    if (R.useCurrentFrame()===4) throw new Error('failed while drawing');
    return <div/>;
  };`);
  const out = path.join(dir,'kept.mp4');
  fs.writeFileSync(out,'previous');
  await assert.rejects(preview('kept.mp4'),/failed while drawing/);
  const result = spawnSync(process.execPath,[...args,'--out',out,'--frames','0-15'],{encoding:'utf8'});
  assert.notEqual(result.status,0);
  assert.match(result.stderr,/frame range/);
  assert.equal(fs.readFileSync(out,'utf8'),'previous');
  assert.deepEqual(fs.readdirSync(dir).filter(name=>name.startsWith('.zerochrome-')),[]);
});
