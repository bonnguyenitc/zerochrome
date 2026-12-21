import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';
import renderer from '../../../packages/renderer/index.js';

const engine = 'skia-preview';
const cli = fileURLToPath(new URL('../cli.mjs',import.meta.url));
const ffmpeg = args=>execFileSync('ffmpeg',['-nostdin','-v','error',...args]);
const streams = file=>JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-of','json',file])).streams;
const rgb = file=>ffmpeg(['-i',file,'-frames:v','1','-pix_fmt','rgb24','-f','rawvideo','-']);
const digest = data=>createHash('sha256').update(data).digest('hex');
const noStaging = dir=>assert.deepEqual(fs.readdirSync(dir).filter(f=>f.startsWith('.zerochrome-')),[]);

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'zc-sdk-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const entry = path.join(dir,'Clip.tsx');
  ffmpeg(['-f','lavfi','-i','sine=frequency=439:duration=2','-ar','44100','-ac','2',path.join(dir,'tone.wav')]);
  fs.writeFileSync(entry,`import React from 'react';
    import * as R from 'remotion';
    const Scene=()=>{
      const frame=R.useCurrentFrame();
      const {slow}=R.getInputProps();
      if (slow) {
        const end=Date.now()+6;
        while(Date.now()<end) {}
      }
      return <>
        <R.AbsoluteFill style={{backgroundColor:frame===5?'#0731dd':'#c10b22'}}/>
        {frame===5 ? <>
          <R.Artifact filename="poster.png" content={R.Artifact.Thumbnail}/>
          <R.Artifact filename="data/name.txt" content="frame five"/>
        </> : null}
        <R.Audio src="tone.wav"/>
      </>;
    };
    export const Root=()=> <>
      <R.Composition id="Video" width={64} height={48} fps={12} durationInFrames={8}
        component={Scene} calculateMetadata={async ({props})=>({
          durationInFrames:props.duration ?? 8,width:props.width ?? 64})}/>
      <R.Still id="Card" width={64} height={48} component={Scene}/>
    </>;`);
  return {dir,entry,opts:{engine,serveUrl:entry,compositionId:'Video'}};
}

test('selection and rendering only validate props against the requested composition',async t=>{
  const {dir,entry}=fixture(t);
  fs.writeFileSync(entry,`import React from 'react';
    import {Composition,AbsoluteFill} from 'remotion';
    const shared={width:64,height:48,fps:12,durationInFrames:2,
      component:()=> <AbsoluteFill style={{backgroundColor:'#d52664'}}/>};
    export const Root=()=> <>
      <Composition {...shared} id="Square" calculateMetadata={({props})=>{
        if(props.shape==='wide') throw new Error('Square rejects wide');
        return {width:48};
      }}/>
      <Composition {...shared} id="Wide" calculateMetadata={({props})=>({width:props.shape==='wide'?96:64})}/>
    </>;`);
  const bundle=path.join(dir,'bundle');
  fs.mkdirSync(bundle);
  fs.writeFileSync(path.join(bundle,'manifest.json'),JSON.stringify({kind:'tsx',entryPoint:entry,
    compositions:['Square','Wide'].map(id=>({id,width:64,height:48,fps:12,durationInFrames:2}))}));
  const opts={engine,serveUrl:bundle,inputProps:{shape:'wide'}};
  await assert.rejects(renderer.getCompositions(opts),/Square rejects wide/);
  const comp=await renderer.selectComposition({...opts,serveUrl:entry,id:'Wide'});
  assert.equal(comp.width,96);
  assert.equal((await renderer.renderStill({...opts,comp:'Wide'})).width,96);
  const frames=await renderer.renderFrames({...opts,compositionId:'Wide',outputDir:path.join(dir,'pngs')});
  assert.equal(frames.width,96);
  const original=process.env.REMOTION_RATTLE_BIN;
  t.after(()=>{
    if (original===undefined) delete process.env.REMOTION_RATTLE_BIN;
    else process.env.REMOTION_RATTLE_BIN=original;
  });
  process.env.REMOTION_RATTLE_BIN=fileURLToPath(new URL('../../../tests/p0/scripts/mock-remotion-rattle',import.meta.url));
  for (const backend of [engine,undefined]) {
    const output=path.join(dir,(backend || 'native')+'.mp4');
    const movie=await renderer.renderMedia({...opts,engine:backend,composition:comp,output,muted:true});
    assert.equal(movie.width,96);
    assert.equal(streams(output)[0].width,96);
  }
  assert.equal((await renderer.renderStill({engine,serveUrl:entry})).width,48);
  noStaging(dir);
});

test('aborting inside calculateMetadata reaps the discovery process before rejecting',async t=>{
  const {dir,entry,opts}=fixture(t);
  const marker=path.join(dir,'discovery.pid');
  const output=path.join(dir,'saved.mp4');
  fs.writeFileSync(output,'keep');
  fs.writeFileSync(entry,`import React from 'react';
    import {Composition} from 'remotion';
    import {writeFileSync} from 'node:fs';
    export const Root=()=> <Composition id="Video" width={64} height={48} fps={12}
      durationInFrames={2} component={()=>null} calculateMetadata={async ()=>{
        writeFileSync(${JSON.stringify(marker)},String(process.pid));
        await new Promise(resolve=>setTimeout(resolve,8000));
        throw new Error('metadata was not cancelled');
      }}/>;`);
  const controller=new AbortController();
  const timer=setInterval(()=>{
    if (fs.existsSync(marker) && fs.statSync(marker).size) controller.abort();
  },10);
  t.after(()=>clearInterval(timer));
  await assert.rejects(renderer.renderMedia({...opts,output,cancelSignal:controller.signal}),{name:'AbortError'});
  const pid=Number(fs.readFileSync(marker,'utf8'));
  assert.ok(pid>0);
  assert.throws(()=>process.kill(pid,0),{code:'ESRCH'});
  await assert.rejects(renderer.getCompositions(entry,{signal:controller.signal,engine}),{name:'AbortError'});
  assert.equal(fs.readFileSync(output,'utf8'),'keep');
  noStaging(dir);
});

test('the JS SDK returns a lossless PNG, scales stills, and keeps sidecars in memory or on disk',async t=>{
  const {opts,dir,entry} = fixture(t);
  const still = await renderer.renderStill({...opts,frame:5});
  const file = path.join(dir,'reference.png');
  execFileSync(process.execPath,[cli,'preview',entry,'--comp','Video','--frame','5','--out',file]);
  assert.equal(still.engine,engine);
  assert.equal(still.bytes,still.data.length);
  assert.deepEqual(still.data,fs.readFileSync(file));
  assert.deepEqual([...rgb(file).subarray(0,3)],[7,49,221]);
  assert.deepEqual(still.artifacts.find(a=>a.filename==='poster.png').content,still.data);
  assert.equal(still.artifacts.find(a=>a.filename==='data/name.txt').content.toString(),'frame five');
  const output = path.join(dir,'small.jpg');
  const card = await renderer.renderStill({...opts,compositionId:'Card',frame:5,output,imageFormat:'jpeg',scale:0.5});
  assert.deepEqual([card.width,card.height,card.output],[32,24,output]);
  assert.equal(streams(output)[0].codec_name,'mjpeg');
  assert.deepEqual(fs.readFileSync(path.join(card.artifactsDir,'poster.png')),still.data);
  noStaging(dir);
});

test('selection, props, partial movies and progress share resolved TSX metadata',async t=>{
  const {opts,dir,entry} = fixture(t);
  const inputProps={duration:14,width:96};
  const bundle=path.join(dir,'bundle');
  fs.mkdirSync(bundle);
  fs.writeFileSync(path.join(bundle,'manifest.json'),JSON.stringify({kind:'tsx',entryPoint:entry,
    compositions:[{id:'Video',width:64,height:48,fps:12,durationInFrames:8}]}));
  const [video,card]=await renderer.getCompositions(bundle,{inputProps,engine});
  assert.deepEqual([video.width,video.durationInFrames,card.isStill],[96,14,true]);
  const composition=await renderer.selectComposition({...opts,id:'Video',inputProps});
  assert.deepEqual(video,composition);
  const outputLocation=path.join(dir,'clip.mp4');
  const progress=[];
  const movie=await renderer.renderMedia({engine,serveUrl:bundle,composition,inputProps,outputLocation,
    frameRange:[3,12],crf:18,onProgress:p=>progress.push([p.progress,fs.existsSync(outputLocation)])});
  assert.deepEqual([movie.width,movie.height,movie.frames,movie.fps,movie.audio,movie.engine],[96,48,9,12,true,engine]);
  assert.equal(movie.sha256,digest(fs.readFileSync(outputLocation)));
  assert.equal(movie.sizeInBytes,fs.statSync(outputLocation).size);
  assert.deepEqual(streams(outputLocation).map(s=>s.codec_name),['h264','aac']);
  assert.equal(streams(outputLocation)[0].nb_frames,'9');
  assert.deepEqual(progress[0],[0,false]);
  assert.deepEqual(progress.at(-1),[1,true]);
  assert.ok(progress.some(([p])=>p>0 && p<1));
  assert.ok(progress.every(([p],i)=>i===0 || p>progress[i-1][0]));
  assert.deepEqual([...rgb(path.join(movie.artifactsDir,'poster.png')).subarray(0,3)],[7,49,221]);
  assert.equal(fs.readFileSync(path.join(movie.artifactsDir,'data/name.txt'),'utf8'),'frame five');
  const muted=await renderer.renderMedia({...opts,muted:true,output:path.join(dir,'clip.webm'),frameRange:'0-3'});
  assert.equal(muted.codec,'vp9');
  assert.equal(muted.audio,false);
  assert.deepEqual(streams(muted.outputPath).map(s=>s.codec_name),['vp9']);
  noStaging(dir);
});

test('invalid inputs and cancelled movies preserve the old export without publishing artifacts',async t=>{
  const {opts,dir}=fixture(t);
  const output=path.join(dir,'saved.mp4');
  fs.writeFileSync(output,'existing');
  const render=extra=>renderer.renderMedia({...opts,output,...extra});
  await assert.rejects(render({engine:'skia-typo'}),/engine must/);
  await assert.rejects(render({compositionId:null,composition:'Missing'}),/Missing/);
  await assert.rejects(render({codec:'vp9'}),/webm/);
  await assert.rejects(render({concurrency:2}),/single rendering worker/);
  await assert.rejects(render({frameRange:[0,9]}),/duration/);
  await assert.rejects(renderer.renderStill({...opts,frame:8}),/outside composition/);
  await assert.rejects(renderer.renderStill({engine,scene:'CONFIG 64 48 12 8'}),/TSX/);
  await assert.rejects(renderer.renderMedia({engine,scene:'CONFIG 64 48 12 8'}),/TSX/);
  const ctrl=new AbortController();
  let done=0;
  await assert.rejects(render({inputProps:{duration:100,slow:true},cancelSignal:ctrl.signal,
    onProgress:p=>{done=p.renderedFrames;if(done>=6)ctrl.abort();}}),{name:'AbortError'});
  assert.ok(done>=6 && done<100);
  assert.equal(fs.readFileSync(output,'utf8'),'existing');
  assert.equal(fs.existsSync(output+'.artifacts'),false);
  await assert.rejects(renderer.renderStill({...opts,signal:ctrl.signal}),{name:'AbortError'});
  noStaging(dir);
});

test('renderFrames exports a stitchable PNG sequence, with relative names and absolute frame events',async t=>{
  const {opts,dir}=fixture(t);
  const events=[];
  const progress=[];
  const outputDir=path.join(dir,'frames');
  const args={...opts,outputDir,frameRange:[3,7]};
  const result=await renderer.renderFrames({...args,
    onProgress:p=>progress.push(p.progress),
    onFrame:({output,index,frame})=>events.push([index,frame,path.basename(output),fs.existsSync(output)])});
  assert.deepEqual(result.frameRange,[3,7]);
  assert.deepEqual([result.engine,result.width,result.height,result.fps],[engine,64,48,12]);
  assert.deepEqual(events,[0,1,2,3].map(i=>[i,i+3,'frame-0000'+i+'.png',true]));
  assert.deepEqual(progress,[0,0.25,0.5,0.75,1]);
  assert.deepEqual([...rgb(result.frames[2]).subarray(0,3)],[7,49,221]);
  assert.deepEqual(fs.readFileSync(result.frames[2]),fs.readFileSync(path.join(result.artifactsDir,'poster.png')));
  const video=await renderer.stitchFramesToVideo({framesDir:outputDir,output:path.join(dir,'stitched.mp4'),fps:12});
  assert.equal(video.frames,4);
  assert.equal(streams(video.outputPath)[0].nb_frames,'4');
  fs.writeFileSync(path.join(outputDir,'notes.txt'),'keep');
  fs.chmodSync(result.frames[0],0o600);
  const next=await renderer.renderFrames({...args,frameRange:[4,8]});
  assert.deepEqual([...rgb(next.frames[1]).subarray(0,3)],[7,49,221]);
  assert.equal(fs.readFileSync(path.join(outputDir,'notes.txt'),'utf8'),'keep');
  if (process.platform!=='win32') assert.equal(fs.statSync(next.frames[0]).mode & 0o777,0o600);
  await assert.rejects(renderer.renderFrames({...args,frameRange:[1,4]}),/Extra numbered frames/);
  assert.deepEqual([...rgb(next.frames[1]).subarray(0,3)],[7,49,221]);
  const stitch=()=>renderer.stitchFramesToVideo({framesDir:outputDir,output:video.outputPath,fps:12});
  const original=fs.readFileSync(video.outputPath);
  fs.unlinkSync(next.frames[1]);
  await assert.rejects(stitch(),/Missing frame/);
  fs.writeFileSync(next.frames[1],'not an image');
  await assert.rejects(stitch(),/stitch failed|Incomplete/);
  assert.deepEqual(fs.readFileSync(video.outputPath),original);
  noStaging(dir);
});

test('an interrupted sequence publish restores earlier frames and removes partial artifacts',async t=>{
  const {opts,dir}=fixture(t);
  const outputDir=path.join(dir,'frames');
  fs.mkdirSync(outputDir);
  const first=path.join(outputDir,'frame-00000.png');
  fs.writeFileSync(first,'existing');
  fs.mkdirSync(path.join(outputDir,'frame-00002.png'));
  await assert.rejects(renderer.renderFrames({...opts,outputDir,frameRange:[3,7]}),/non-file/);
  assert.equal(fs.readFileSync(first,'utf8'),'existing');
  assert.deepEqual(fs.readdirSync(outputDir).sort(),['frame-00000.png','frame-00002.png']);
  assert.equal(fs.existsSync(outputDir+'.artifacts'),false);
  noStaging(dir);
});
