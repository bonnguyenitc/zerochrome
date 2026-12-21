// Compare actual public names, independently of the behavioral tests.
// With --latest, check the npm registry for drift without installing anything.
import {createRequire} from 'node:module';
import {execFileSync} from 'node:child_process';
import {createRuntime} from '../src/runtime.mjs';

const require = createRequire(import.meta.url);
const upstream = require('remotion');
const runtime = createRuntime().Remotion;
const names = Object.keys(upstream).sort();
const missing = names.filter(name => runtime[name] === undefined);
const pinned = require('../package.json').dependencies;
const packages = Object.keys(pinned).filter(name => name === 'remotion' || name.startsWith('@remotion/'));
const mismatched = packages.filter(name => pinned[name] !== upstream.VERSION
  || require(name + '/package.json').version !== upstream.VERSION);
const report = {
  reference: upstream.VERSION,
  coreExports: names.length,
  namesPresent: names.length - missing.length,
  missing,
  mismatched,
};
if (process.argv.includes('--latest')) {
  const npm = process.platform === 'win32' ? 'npm.cmd' : 'npm';
  report.latest = JSON.parse(execFileSync(npm, ['view', 'remotion', 'version', '--json'],
    {encoding: 'utf8', timeout: 30000})).trim();
}
console.log(JSON.stringify(report, null, 2));
if (mismatched.length || upstream.VERSION !== runtime.VERSION || (report.latest && report.latest !== upstream.VERSION)) {
  console.error('Remotion versions differ. Review upstream changes and run npm run test:parity before updating the pins.');
  process.exitCode = 1;
}
