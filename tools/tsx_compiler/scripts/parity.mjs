// Compare actual public names, independently of the behavioral tests.
// With --latest, check the npm registry for drift without installing anything.
import {createRequire} from 'node:module';
import {execFileSync} from 'node:child_process';
import {createRuntime} from '../src/runtime.mjs';
import {createPresentationModules} from '../src/loader.mjs';
import {effectModule,effectPackage} from '../shaders/effects.mjs';
import {shaderAvailable} from '../shaders/webgl.mjs';
import {canvasAvailable} from '../preview/binding.mjs';

const require = createRequire(import.meta.url);
const upstream = require('remotion');
const runtime = createRuntime().Remotion;
const names = Object.keys(upstream).sort();
const missing = names.filter(name => runtime[name] === undefined);
const tags = Object.keys(upstream.Interactive).filter(name=>/^[A-Z]/.test(name)).sort();
const interactive = {upstream:tags.length,
  missing:tags.filter(name=>typeof runtime.Interactive?.[name]!=='function')};
const pinned = require('../package.json').dependencies;
const packages = Object.keys(pinned).filter(name => name === 'remotion' || name.startsWith('@remotion/'));
const mismatched = packages.filter(name => pinned[name] !== upstream.VERSION
  || require(name + '/package.json').version !== upstream.VERSION);
// Read the installed package's export map and the loader's actual resolution
// table. A presentation that substitutes a different effect is a separate gap.
const subpaths = Object.keys(require('@remotion/transitions/package.json').exports)
  .filter(key=>key.startsWith('./') && key!=='./package.json').map(key=>key.slice(2)).sort();
const {subpaths:modules} = createPresentationModules();
const presentations = {upstream:subpaths.length,direct:[],requiresSkia:[],requiresWebGL:[],fallbacks:{},missing:[]};
for (const name of subpaths) {
  if (!Object.hasOwn(modules,name)) {
    presentations.missing.push(name);
    continue;
  }
  const descriptor = modules[name].default({width:128,height:72});
  if (descriptor.requiresSkia) presentations.requiresSkia.push(name);
  if (descriptor.requiresWebGL) presentations.requiresWebGL.push(name);
  if (descriptor.unavailable) presentations.missing.push(name);
  else if (descriptor.approximatedWith) presentations.fallbacks[name] = descriptor.kind;
  else presentations.direct.push(name);
}
const pkg = effectPackage();
const effectPin = require('../shaders/package.json').dependencies['@remotion/effects'];
if (effectPin!==upstream.VERSION || (pkg && pkg.version!==effectPin)) mismatched.push('@remotion/effects');
const effects = {installed:pkg?.version ?? null,available:Boolean(pkg && canvasAvailable() && shaderAvailable()),
  subpaths:0,factories:0};
if (effects.available) {
  for (const path of Object.keys(pkg.exports).filter(k=>/^\.\/[a-z0-9-]+$/.test(k))) {
    const mod = effectModule('@remotion/effects'+path.slice(1));
    effects.subpaths++;
    effects.factories += Object.values(mod).filter(v=>typeof v==='function').length;
  }
}
const report = {
  reference: upstream.VERSION,
  coreExports: names.length,
  namesPresent: names.length - missing.length,
  missing,
  interactive,
  renderModeOnly:['Interactive','prefetch','useBufferState','watchStaticFile','Experimental.useIsPlayer'],
  removedUpstream:['Experimental.Clipper','Experimental.Null'],
  presentations,
  effects,
  mismatched,
};
if (process.argv.includes('--latest')) {
  const npmCli = process.platform==='win32' && process.env.npm_execpath;
  const command = npmCli ? process.execPath : 'npm';
  const args = [...(npmCli ? [npmCli] : []),'view','remotion','version','--json'];
  report.latest = JSON.parse(execFileSync(command, args,
    {encoding: 'utf8', timeout: 30000})).trim();
}
console.log(JSON.stringify(report, null, 2));
if (mismatched.length || upstream.VERSION !== runtime.VERSION || (report.latest && report.latest !== upstream.VERSION)) {
  console.error('Remotion versions differ. Review upstream changes and run npm run test:parity before updating the pins.');
  process.exitCode = 1;
}
