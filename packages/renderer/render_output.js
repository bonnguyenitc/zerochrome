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

  publish() {
    if (!fs.statSync(this.media).size) throw new Error('Rendered file is empty');
    // A rename replaces the inode. Carry the previous file's access bits
    // forward even when the encoder's default mode is more permissive.
    const previous = fs.statSync(this.target,{throwIfNoEntry:false});
    if (previous?.isFile()) fs.chmodSync(this.media,previous.mode & 0o777);
    let folder;
    try {
      if (this.entries.length) {
        folder = this.reserveDirectory();
        for (const name of fs.readdirSync(this.files)) {
          fs.renameSync(path.join(this.files,name),path.join(folder,name));
        }
      }
      fs.renameSync(this.media,this.target);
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
