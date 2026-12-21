'use strict';
const fs = require('node:fs');
const path = require('node:path');

function validateName(filename) {
  if (typeof filename!=='string' || filename.split('/').some(part=>
    !/^[0-9a-zA-Z!_.'()&$@=;,+-]+$/.test(part) || part.endsWith('.') ||
    /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)/i.test(part))) {
    throw new Error('Artifact filename must be a portable relative path with forward slashes');
  }
}

// Use the same namespace for in-memory results and files. Reserve directory
// prefixes too so a batch can't have both "tracks" and "tracks/en.vtt".
function validateArtifactNames(artifacts,seen=new Set()) {
  for (const {filename} of artifacts) {
    validateName(filename);
    const key = filename.toLowerCase();
    if (seen.has(key)) throw new Error('Duplicate Artifact filename '+filename);
    if (seen.has(key+'/')) throw new Error('Artifact filename conflicts with a directory: '+filename);
    for (let i=key.indexOf('/');i>=0;i=key.indexOf('/',i+1)) {
      const prefix = key.slice(0,i);
      if (seen.has(prefix)) throw new Error('Artifact directory conflicts with a file: '+filename);
      seen.add(prefix+'/');
    }
    seen.add(key);
  }
}

// Stage the primary file and sidecars on the output filesystem. A failed or
// cancelled render must never truncate a previously exported movie or poster.
class RenderOutput {
  constructor(out) {
    this.target = path.resolve(out);
    const parent = path.dirname(this.target);
    fs.mkdirSync(parent,{recursive:true});
    this.dir = fs.mkdtempSync(path.join(parent,'.zerochrome-render-'));
    this.media = path.join(this.dir,'media'+path.extname(this.target));
    this.files = path.join(this.dir,'artifacts');
    this.entries = [];
    this.names = new Set();
  }

  writeArtifacts(artifacts,bytesFor) {
    if (!artifacts?.length) return;
    validateArtifactNames(artifacts,this.names);
    for (const artifact of artifacts) {
      const {filename,content,...details} = artifact;
      const output = path.join(this.files,filename);
      const data = bytesFor(artifact);
      fs.mkdirSync(path.dirname(output),{recursive:true});
      fs.writeFileSync(output,data,{flag:'wx'});
      this.entries.push({filename,...details,bytes:data.length});
    }
  }

  reserveDirectory() {
    // Keep previous renders and unrelated files intact on repeated exports.
    for (let i=1;;i++) {
      const dir = this.target+'.artifacts'+(i===1?'':'-'+i);
      try {
        fs.mkdirSync(dir,{mode:0o700});
        return dir;
      } catch (error) {
        if (error.code!=='EEXIST') throw error;
      }
    }
  }

  publishSequence(total) {
    const names = new Set();
    for (let i=0;i<total;i++) {
      const name = 'frame-'+String(i).padStart(5,'0')+'.png';
      const frame = fs.lstatSync(path.join(this.media,name));
      if (!frame.isFile() || !frame.size) throw new Error('Missing frame '+name);
      names.add(name);
    }
    if (!names.size || fs.readdirSync(this.media).length!==names.size) throw new Error('Unexpected frame count');
    if (!fs.existsSync(this.target)) {
      fs.renameSync(this.media,this.target);
      return;
    }
    if (!fs.lstatSync(this.target).isDirectory()) throw new Error('Frame output must be a directory');
    // A stale tail from a longer movie would be included by the stitcher.
    // Keep unrelated files, and never silently remove extra numbered frames.
    for (const name of fs.readdirSync(this.target)) {
      if (/^frame-\d+\.png$/i.test(name) && !names.has(name)) {
        throw new Error('Extra numbered frames in '+this.target+'. Choose a fresh frame directory.');
      }
    }
    const changes=[];
    try {
      for (const name of names) {
        const from = path.join(this.media,name);
        const to = path.join(this.target,name);
        const existing = fs.lstatSync(to,{throwIfNoEntry:false});
        let backup;
        if (existing) {
          if (!existing.isFile()) throw new Error('Cannot replace non-file frame '+name);
          fs.chmodSync(from,existing.mode & 0o777);
          backup = path.join(this.dir,'prior-'+name);
          fs.renameSync(to,backup);
        }
        changes.push({to,backup});
        fs.renameSync(from,to);
      }
    } catch (error) {
      for (const {to,backup} of changes.reverse()) {
        if (backup) fs.renameSync(backup,to);
        else fs.rmSync(to,{force:true});
      }
      throw error;
    }
  }

  publish({sequence=false,frames}={}) {
    if (!sequence && !fs.statSync(this.media).size) throw new Error('Rendered file is empty');
    // A rename replaces the inode. Carry the previous file's access bits
    // forward even when the encoder's default mode is more permissive.
    const previous = fs.statSync(this.target,{throwIfNoEntry:false});
    if (!sequence && previous?.isFile()) fs.chmodSync(this.media,previous.mode & 0o777);
    let folder;
    try {
      if (this.entries.length) {
        folder = this.reserveDirectory();
        for (const name of fs.readdirSync(this.files)) {
          fs.renameSync(path.join(this.files,name),path.join(folder,name));
        }
      }
      if (sequence) this.publishSequence(frames);
      else fs.renameSync(this.media,this.target);
      return folder ? {artifactsDir:folder,artifacts:this.entries} : {};
    } catch (error) {
      if (folder) fs.rmSync(folder,{recursive:true,force:true});
      throw error;
    }
  }

  close() {
    fs.rmSync(this.dir,{recursive:true,force:true});
  }
}

module.exports = { RenderOutput, validateName, validateArtifactNames };
