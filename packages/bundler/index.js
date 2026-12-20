'use strict';
/**
 * @remotion-rattle/bundler
 *
 * Self-contained bundler for Remotion-Rattle compositions.
 *
 * For `.rscene` and `.json` inputs it copies the entry into a serveUrl-style
 * bundle directory with a content-addressed manifest (`manifest.json` and
 * `bundle-<sha256>.json`).  For `.tsx` inputs it uses `tools/tsx_compiler`
 * when present, otherwise falls back to `tools/tsx2rscene.py`, otherwise
 * produces a manifest that references the source entry with a clear warning.
 */

const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawn, spawnSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..', '..');
const DEFAULT_TSX_BRIDGE = path.join(ROOT, 'tools', 'tsx_compiler', 'src', 'sdk_bridge_cli.mjs');

function tsxBridgePath() {
  const env = process.env.REMOTION_TSX_BRIDGE_CLI;
  if (env && env.trim()) return path.resolve(env.trim());
  return DEFAULT_TSX_BRIDGE;
}

function tsxBridgeExists() {
  const env = process.env.REMOTION_TSX_BRIDGE_CLI;
  if (env && env.trim()) return true;
  return fs.existsSync(DEFAULT_TSX_BRIDGE);
}

function normalizeTsxComposition(c, idx) {
  const out = {
    id: String(c && c.id !== undefined && c.id !== null ? c.id : `composition-${idx}`),
    width: Number((c && c.width) || 640),
    height: Number((c && c.height) || 360),
    fps: Number((c && c.fps) || 30),
    durationInFrames: Number(c && (c.durationInFrames !== undefined ? c.durationInFrames : c.duration) || 120),
    defaultProps: c && c.defaultProps && typeof c.defaultProps === 'object' ? c.defaultProps : {},
    isStill: !!(c && c.isStill),
  };
  if (c && c.propsSchema !== undefined) out.propsSchema = c.propsSchema;
  if (c && c.folder !== undefined && c.folder !== null) out.folder = c.folder;
  return out;
}

/** Invoke Tier A TSX bridge `compositions` subcommand (single JSON on stdin/stdout). */
function callTsxCompositions(entryAbs, inputProps) {
  return new Promise((resolve, reject) => {
    const bridge = tsxBridgePath();
    if (!fs.existsSync(bridge)) {
      const err = new Error(`TSX compiler bridge not found: ${bridge}`);
      err.code = 'ERR_TSX_BRIDGE_MISSING';
      reject(err);
      return;
    }
    let child;
    try {
      child = spawn(process.execPath, [bridge, 'compositions'], {
        cwd: ROOT,
        stdio: ['pipe', 'pipe', 'pipe'],
      });
    } catch (err) {
      reject(err);
      return;
    }
    const outChunks = [];
    const errChunks = [];
    let settled = false;
    const done = (fn, val) => {
      if (settled) return;
      settled = true;
      fn(val);
    };
    child.stdout.on('data', (d) => outChunks.push(d));
    child.stderr.on('data', (d) => errChunks.push(d));
    child.stdin.on('error', () => {});
    child.on('error', (err) => done(reject, err));
    child.on('close', (code) => {
      const stdout = Buffer.concat(outChunks).toString('utf8').trim();
      const stderr = Buffer.concat(errChunks).toString('utf8').trim();
      let result = null;
      if (stdout) {
        try { result = JSON.parse(stdout); } catch (e) { result = null; }
      }
      if (code !== 0 || !result || result.ok !== true) {
        const msg = (result && result.error) || stderr || stdout || `bridge exited with code ${code}`;
        const err = new Error(`TSX bridge compositions failed: ${msg}`);
        err.code = 'ERR_TSX_BRIDGE';
        done(reject, err);
        return;
      }
      if (!Array.isArray(result.compositions)) {
        done(reject, new Error('TSX bridge compositions response missing compositions array'));
        return;
      }
      done(resolve, {
        compositions: result.compositions.map(normalizeTsxComposition),
        entry: result.entry || entryAbs,
        sha256: result.sha256 || null,
      });
    });
    try {
      child.stdin.end(JSON.stringify({
        entry: entryAbs,
        inputProps: inputProps && typeof inputProps === 'object' ? inputProps : {},
      }));
    } catch (err) {
      try { child.kill('SIGKILL'); } catch (e) { /* ignore */ }
      done(reject, err);
    }
  });
}

function parseRsceneConfig(sceneText) {
  let w = 640, h = 360, fps = 30, dur = 120;
  const lines = String(sceneText).split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.replace(/^[ \t]+/, '');
    if (!line || line.startsWith('#')) continue;
    const m = /^CONFIG(?:\s|$)(.*)$/.exec(line);
    if (!m) continue;
    const nums = m[1].trim().split(/\s+/).slice(0, 4).map((x) => {
      return /^-?\d+$/.test(x) ? Number(x) : NaN;
    });
    if (nums.length < 4 || nums.some((n) => !Number.isFinite(n) || n < 1)) continue;
    if (nums[0] > 2147483647 || nums[1] > 2147483647 || nums[2] > 1000000 || nums[3] > 4294967295) continue;
    [w, h, fps, dur] = nums;
  }
  return { width: w, height: h, fps, duration: dur };
}

function compositionsFromRscene(sceneText, id) {
  const cfg = parseRsceneConfig(sceneText);
  return [{
    id: id || 'main',
    width: cfg.width,
    height: cfg.height,
    fps: cfg.fps,
    durationInFrames: cfg.duration,
  }];
}

function compositionsFromJson(data, fallbackId) {
  const out = [];
  const pushComp = (c, idx) => {
    if (!c || typeof c !== 'object') return;
    const width = Number(c.width || c.w || 640);
    const height = Number(c.height || c.h || 360);
    const fps = Number(c.fps || 30);
    const dur = Number(c.durationInFrames || c.duration || c.duration_frames || 120);
    out.push({
      id: String(c.id || (idx === 0 ? (data.id || fallbackId || 'main') : `composition-${idx}`)),
      width,
      height,
      fps,
      durationInFrames: dur,
    });
  };
  if (Array.isArray(data.compositions)) {
    data.compositions.forEach((c, i) => pushComp(c, i));
  } else if (Array.isArray(data.composition)) {
    data.composition.forEach((c, i) => pushComp(c, i));
  } else {
    pushComp(data, 0);
  }
  if (out.length === 0) {
    pushComp({ id: data.id || fallbackId || 'main' }, 0);
  }
  return out;
}

function findTsxCompiler() {
  const dir = path.join(ROOT, 'tools', 'tsx_compiler');
  for (const name of ['cli.js', 'cli.mjs', 'cli.cjs', 'cli.py']) {
    const p = path.join(dir, name);
    if (fs.existsSync(p)) return p;
  }
  return null;
}

function convertTsxFallback(entryPoint, outDir) {
  const script = path.join(ROOT, 'tools', 'tsx2rscene.py');
  if (!fs.existsSync(script)) return null;
  const outScene = path.join(outDir, 'scene.rscene');
  const res = spawnSync('python3', [script, entryPoint, '--out', outScene], {
    cwd: ROOT,
    encoding: 'utf8',
    timeout: 60000,
  });
  if (res.status === 0 && fs.existsSync(outScene)) {
    const text = fs.readFileSync(outScene, 'utf8');
    if (/^\s*(#|RSCENE|CONFIG|RENDER)/m.test(text)) {
      return outScene;
    }
  }
  return null;
}

/**
 * bundle({ entryPoint, outDir? }) -> Promise<string> (serveUrl-style dir)
 */
async function bundle(options) {
  if (!options || typeof options !== 'object' || !options.entryPoint) {
    throw new Error('bundle() requires { entryPoint }');
  }
  const entryAbs = path.resolve(String(options.entryPoint));
  if (!fs.existsSync(entryAbs) || !fs.statSync(entryAbs).isFile()) {
    throw new Error(`Entry point not found: ${entryAbs}`);
  }
  const ext = path.extname(entryAbs).toLowerCase();
  const stem = path.basename(entryAbs, ext);
  const raw = fs.readFileSync(entryAbs);
  const hash = crypto.createHash('sha256').update(raw).digest('hex');
  const bundleDir = options.outDir
    ? path.resolve(String(options.outDir))
    : path.join(os.tmpdir(), 'remotion-rattle-bundles', `${stem}-${hash.slice(0, 12)}`);
  fs.mkdirSync(bundleDir, { recursive: true });

  const sourceDir = path.dirname(entryAbs);
  let kind = 'rscene';
  let scenePath = null;
  let compositions = [];
  const warnings = [];

  if (ext === '.rscene') {
    kind = 'rscene';
    const text = raw.toString('utf8');
    scenePath = path.join(bundleDir, 'scene.rscene');
    fs.writeFileSync(scenePath, raw);
    compositions = compositionsFromRscene(text, stem);
  } else if (ext === '.json') {
    kind = 'json';
    let data = null;
    try {
      data = JSON.parse(raw.toString('utf8'));
    } catch (err) {
      throw new Error(`Invalid JSON entry point ${entryAbs}: ${err.message}`);
    }
    scenePath = path.join(bundleDir, 'input.json');
    fs.writeFileSync(scenePath, raw);
    compositions = compositionsFromJson(data, stem);
  } else if (ext === '.tsx' || ext === '.jsx' || ext === '.ts') {
    kind = 'tsx';
    if (tsxBridgeExists()) {
      // Real Tier A TSX compiler bridge (fixed subprocess JSON protocol).
      const bridged = await callTsxCompositions(entryAbs, options.inputProps || {});
      const txManifest = {
        format: 'rattle-tsx-bundle',
        version: 1,
        kind: 'tsx',
        entryPoint: entryAbs,
        entrySha256: hash,
        compositions: bridged.compositions,
      };
      fs.writeFileSync(path.join(bundleDir, 'manifest.json'), JSON.stringify(txManifest, null, 2) + '\n');
      return bundleDir;
    }
    warnings.push('TSX bridge (tools/tsx_compiler/src/sdk_bridge_cli.mjs) not found; using legacy fallback');
    const compiler = findTsxCompiler();
    if (compiler) {
      const res = spawnSync('node', [compiler, 'compositions', entryAbs], {
        cwd: ROOT,
        encoding: 'utf8',
        timeout: 60000,
      });
      if (res.status === 0) {
        try {
          const parsed = JSON.parse(res.stdout);
          compositions = Array.isArray(parsed) ? parsed : (parsed.compositions || []);
          const converted = res.stdout.match(/"rscenePath"\s*:\s*"([^"]+)"/);
          if (converted) scenePath = converted[1];
        } catch (err) {
          warnings.push(`tsx_compiler returned non-JSON output: ${err.message}`);
        }
      } else {
        warnings.push(`tsx_compiler failed: ${(res.stderr || '').trim()}`);
      }
    }
    if (!scenePath || !fs.existsSync(scenePath)) {
      const converted = convertTsxFallback(entryAbs, bundleDir);
      if (converted) {
        scenePath = converted;
        kind = 'rscene';
        compositions = compositionsFromRscene(fs.readFileSync(converted, 'utf8'), stem);
        warnings.push('converted TSX via tools/tsx2rscene.py fallback');
      } else {
        warnings.push('TSX input left unbundled; install tools/tsx_compiler for full TSX support');
        scenePath = null;
        compositions = [];
      }
    }
  } else {
    throw new Error(`Unsupported entry point extension: ${ext}`);
  }

  const hashedName = `bundle-${hash}.json`;
  const manifest = {
    version: 1,
    bundleHash: hash,
    hashedManifest: hashedName,
    kind,
    entryPoint: entryAbs,
    sourcePath: entryAbs,
    scenePath,
    assetRoot: sourceDir,
    compositions,
    warnings,
  };
  const manifestText = JSON.stringify(manifest, null, 2) + '\n';
  fs.writeFileSync(path.join(bundleDir, 'manifest.json'), manifestText);
  fs.writeFileSync(path.join(bundleDir, hashedName), manifestText);
  return bundleDir;
}

function readBundleManifest(bundleDir) {
  const p = path.join(bundleDir, 'manifest.json');
  if (!fs.existsSync(p)) return null;
  return JSON.parse(fs.readFileSync(p, 'utf8'));
}

module.exports = {
  bundle,
  readBundleManifest,
  parseRsceneConfig,
  compositionsFromRscene,
  compositionsFromJson,
  tsxBridgePath,
  tsxBridgeExists,
  callTsxCompositions,
};
