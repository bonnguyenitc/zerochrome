// A composition can emit additional files from particular frames. Sidecars
// never become visual layers or arbitrary paths relative to the process cwd.
import path from 'node:path';
import output from '../../../packages/renderer/render_output.js';

const {validateName} = output;
export const {RenderOutput,validateArtifactNames} = output;
export const thumbnail = Symbol('Artifact.Thumbnail');

export function describeArtifact({filename,content,downloadBehavior=null},frame,compositionFrame) {
  validateName(filename);
  let behavior = null;
  if (downloadBehavior!==null) {
    const {type,fileName=null} = downloadBehavior;
    if (type==='play-in-browser') behavior = {type};
    else if (type==='download' && (fileName===null || typeof fileName==='string')) behavior = {type,fileName};
    else throw new Error('Invalid Artifact downloadBehavior');
  }
  const common = {filename,frame,compositionFrame,downloadBehavior:behavior};
  if (content===thumbnail) {
    const ext = path.extname(filename).toLowerCase();
    const format = {'.png':'png','.jpg':'jpeg','.jpeg':'jpeg','.webp':'webp'}[ext];
    if (!format) throw new Error('Artifact.Thumbnail needs a .png, .jpeg, .jpg or .webp filename');
    return {...common,contentType:'thumbnail',format};
  }
  if (typeof content==='string') return {...common,contentType:'text',content};
  if (ArrayBuffer.isView(content) && Object.prototype.toString.call(content)==='[object Uint8Array]') {
    return {...common,contentType:'binary',content:Buffer.from(content).toString('base64')};
  }
  throw new Error('Artifact content must be a string, a Uint8Array or Artifact.Thumbnail');
}

export function artifactBytes(artifact,encodeThumbnail) {
  if (artifact.contentType==='thumbnail') return encodeThumbnail(artifact.format,artifact.compositionFrame);
  return Buffer.from(artifact.content,artifact.contentType==='binary'?'base64':'utf8');
}
