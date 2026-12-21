'use strict';
/**
 * Tier A TSX compiler bridge client.
 *
 * Speaks the fixed subprocess JSON protocol implemented by
 *   tools/tsx_compiler/src/sdk_bridge_cli.mjs
 * (override path for tests via REMOTION_TSX_BRIDGE_CLI).
 *
 * Protocol summary:
 *   node sdk_bridge_cli.mjs <subcommand>  < stdin-json  > stdout-one-json
 *   subcommands: `compositions`, `render-media`, `render-preview`
 */

const fs = require('fs');
const os = require('os');
const path = require('path');
const { spawn } = require('child_process');

const ROOT = path.resolve(__dirname, '..', '..');
const DEFAULT_BRIDGE = path.join(ROOT, 'tools', 'tsx_compiler', 'src', 'sdk_bridge_cli.mjs');

function bridgePath() {
  const env = process.env.REMOTION_TSX_BRIDGE_CLI;
  if (env && env.trim()) return path.resolve(env.trim());
  return DEFAULT_BRIDGE;
}

function bridgeExplicitEnv() {
  const env = process.env.REMOTION_TSX_BRIDGE_CLI;
  return !!(env && env.trim());
}

function bridgeExists() {
  return fs.existsSync(bridgePath());
}

function abortError(message) {
  const err = new Error(message || 'The operation was aborted');
  err.name = 'AbortError';
  err.code = 'ERR_CANCELLED';
  err.cancelled = true;
  return err;
}

function normalizeComposition(c, idx) {
  const i = idx || 0;
  const out = {
    id: String(c && c.id !== undefined && c.id !== null ? c.id : `composition-${i}`),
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

/**
 * Run one bridge subcommand.  Resolves { status, result, stderr } where
 * `result` is the single JSON object written to stdout (or null if stdout was
 * not valid JSON). Rejects on spawn failure, cancellation or invalid input.
 */
function callBridge(subcommand, request, options = {}) {
  return new Promise((resolve, reject) => {
    const { cancelSignal } = options;
    if (cancelSignal?.aborted) return reject(abortError());
    const bridge = bridgePath();
    if (!fs.existsSync(bridge)) {
      const err = new Error(`TSX compiler bridge not found: ${bridge}`);
      err.code = 'ERR_TSX_BRIDGE_MISSING';
      reject(err);
      return;
    }
    let child;
    try {
      child = spawn(process.execPath, [bridge, subcommand], {
        cwd: ROOT,
        detached: process.platform !== 'win32',
        stdio: ['pipe', 'pipe', 'pipe'],
      });
    } catch (err) {
      reject(err);
      return;
    }
    const outChunks = [];
    const errChunks = [];
    let settled = false;
    // Metadata may be waiting on network I/O or running synchronous user code.
    // Reap the whole group before reporting cancellation to the caller.
    const onAbort = () => killProcessGroup(child.pid);
    const finish = (fn, val) => {
      if (settled) return;
      settled = true;
      cancelSignal?.removeEventListener?.('abort', onAbort);
      if (cancelSignal?.aborted) return reject(abortError());
      fn(val);
    };
    child.stdout.on('data', (d) => outChunks.push(d));
    child.stderr.on('data', (d) => errChunks.push(d));
    child.stdin.on('error', () => {});
    child.on('error', (err) => finish(reject, err));
    child.on('close', (code, signal) => {
      const stdout = Buffer.concat(outChunks).toString('utf8').trim();
      const stderr = Buffer.concat(errChunks).toString('utf8');
      let result = null;
      if (stdout) {
        try {
          result = JSON.parse(stdout);
        } catch (e) {
          result = null;
        }
      }
      finish(resolve, { status: code === null ? -1 : code, signal, result, stdout, stderr });
    });
    cancelSignal?.addEventListener?.('abort', onAbort, {once: true});
    if (cancelSignal?.aborted) return onAbort();
    // Write one JSON object and close stdin.
    try {
      child.stdin.end(JSON.stringify(request));
    } catch (err) {
      try { child.kill('SIGKILL'); } catch (e) { /* ignore */ }
      finish(reject, err);
    }
  });
}

/**
 * Query compositions from the Tier A TSX compiler.
 * Returns { compositions: normalized[], entry, sha256 }.
 */
async function compositionsBridge({ entry, inputProps, engine, selectedId, cancelSignal } = {}) {
  if (!entry) throw new Error('compositionsBridge requires entry path');
  const entryAbs = path.resolve(String(entry));
  const props = inputProps && typeof inputProps === 'object' ? inputProps : {};
  const res = await callBridge('compositions',
    { entry: entryAbs, inputProps: props, engine, selectedId }, { cancelSignal });
  const { status, result, stdout, stderr } = res;
  if (status !== 0 || !result || result.ok !== true) {
    const msg = (result && result.error) || stderr.trim() || stdout || `tsx bridge exited with code ${status}`;
    const err = new Error(`TSX bridge compositions failed: ${msg}`);
    err.code = 'ERR_TSX_BRIDGE';
    err.stdout = stdout;
    err.stderr = stderr;
    throw err;
  }
  if (!Array.isArray(result.compositions)) {
    throw new Error('TSX bridge compositions response missing compositions array');
  }
  return {
    compositions: result.compositions.map(normalizeComposition),
    entry: result.entry || entryAbs,
    sha256: result.sha256 || null,
  };
}

function killProcessGroup(pid) {
  if (!pid) return;
  try {
    process.kill(-pid, 'SIGKILL');
    return;
  } catch (e) { /* fall through */ }
  try {
    process.kill(pid, 'SIGKILL');
  } catch (e) { /* ignore */ }
}

/**
 * Render a composition through the Tier A bridge's `render-media` subcommand.
 * Streams progress via NDJSON `progressFile` polling and cancellation via the
 * `${progressFile}.cancel` marker plus process-group SIGKILL after a 2s grace.
 *
 * Returns the bridge success JSON object:
 *   { ok, outMp4, width, height, fps, frames, sha256, artifactsDir?, artifacts? }
 */
async function renderMediaBridge({
  entry,
  id,
  inputProps,
  outMp4,
  previewOutput,
  still = false,
  sequence = false,
  scale,
  quality,
  pixelFormat,
  frameRange,
  codec,
  crf,
  muted,
  concurrency,
  onProgress,
  cancelSignal,
} = {}) {
  if (!entry) throw new Error('renderMediaBridge requires entry path');
  if (!outMp4 && !previewOutput) throw new Error('renderMediaBridge requires output path');
  // Use a distinct command so an older custom bridge never silently renders
  // a native movie for an explicit preview request.
  const command = previewOutput ? 'render-preview' : 'render-media';
  const codecName = String(codec || 'h264').toLowerCase();
  if (!previewOutput && codecName !== 'h264' && codecName !== 'vp9') {
    throw new Error(`TSX renderMedia supports codecs: h264, vp9 (got ${codec})`);
  }
  if (cancelSignal && cancelSignal.aborted) {
    throw abortError('render cancelled before start');
  }
  const entryAbs = path.resolve(String(entry));
  const outAbs = path.resolve(String(previewOutput || outMp4));
  fs.mkdirSync(path.dirname(outAbs), { recursive: true });

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'remotion-rattle-tsx-'));
  const progressFile = path.join(tmpDir, 'progress.ndjson');
  const cancelMarker = `${progressFile}.cancel`;

  const request = {
    entry: entryAbs,
    id: id === undefined || id === null ? null : String(id),
    inputProps: inputProps && typeof inputProps === 'object' ? inputProps : {},
    ...(previewOutput ? {out:outAbs,still,sequence,scale,quality,pixelFormat} : {outMp4:outAbs}),
    frameRange: Array.isArray(frameRange) && frameRange.length === 2
      ? [Number(frameRange[0]), Number(frameRange[1])] : null,
    codec: previewOutput ? codec : codecName,
    crf: crf === undefined || crf === null ? null : Number(crf),
    muted: !!muted,
    concurrency: Number(concurrency) > 0 ? Number(concurrency) : 1,
    progressFile,
  };

  return new Promise((resolve, reject) => {
    if (cancelSignal && cancelSignal.aborted) {
      fs.rmSync(tmpDir, { recursive: true, force: true });
      reject(abortError('render cancelled before start'));
      return;
    }
    const bridge = bridgePath();
    if (!fs.existsSync(bridge)) {
      fs.rmSync(tmpDir, { recursive: true, force: true });
      const err = new Error(`TSX compiler bridge not found: ${bridge}`);
      err.code = 'ERR_TSX_BRIDGE_MISSING';
      reject(err);
      return;
    }
    let child;
    try {
      child = spawn(process.execPath, [bridge, command], {
        cwd: ROOT,
        stdio: ['pipe', 'pipe', 'pipe'],
        detached: process.platform !== 'win32',
      });
    } catch (err) {
      fs.rmSync(tmpDir, { recursive: true, force: true });
      reject(err);
      return;
    }

    const outChunks = [];
    const errChunks = [];
    let settled = false;
    let childExited = false;
    let cancelled = false;
    let graceTimer = null;
    let pollTimer = null;
    let offset = 0;
    let pendingText = '';
    let lastRendered = -1;
    let lastProgress = -1;
    let totalFromProgress = null;

    const report = (renderedFrames, totalFrames, force) => {
      if (typeof onProgress !== 'function') return;
      const rf = Number(renderedFrames);
      if (!Number.isFinite(rf)) return;
      if (!force && rf <= lastRendered) return;
      lastRendered = rf;
      const total = Number(totalFrames) || totalFromProgress || 0;
      if (total > 0) totalFromProgress = total;
      const progress = total > 0 ? Math.min(1, rf / total) : 0;
      lastProgress = progress;
      try {
        onProgress({
          renderedFrames: rf,
          encodedFrames: rf,
          progress,
          totalFrames: total || undefined,
        });
      } catch (e) { /* user callback errors never abort render */ }
    };

    const dispatchLine = (line) => {
      const trimmed = line.trim();
      if (!trimmed) return;
      let obj;
      try {
        obj = JSON.parse(trimmed);
      } catch (e) {
        return;
      }
      if (!obj || typeof obj.renderedFrames !== 'number') return;
      report(obj.renderedFrames, obj.totalFrames, false);
    };

    const readProgress = () => {
      let stat;
      try {
        stat = fs.statSync(progressFile);
      } catch (e) {
        return;
      }
      if (stat.size <= offset) return;
      const fd = fs.openSync(progressFile, 'r');
      try {
        const buf = Buffer.alloc(stat.size - offset);
        const n = fs.readSync(fd, buf, 0, buf.length, offset);
        if (n <= 0) return;
        offset += n;
        const text = pendingText + buf.subarray(0, n).toString('utf8');
        const lines = text.split('\n');
        pendingText = lines.pop();
        for (const line of lines) dispatchLine(line);
      } finally {
        try { fs.closeSync(fd); } catch (e) { /* ignore */ }
      }
    };

    const cleanup = () => {
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      if (graceTimer) { clearTimeout(graceTimer); graceTimer = null; }
      if (cancelSignal && typeof cancelSignal.removeEventListener === 'function') {
        cancelSignal.removeEventListener('abort', onAbort);
      }
      try { fs.rmSync(tmpDir, { recursive: true, force: true }); } catch (e) { /* ignore */ }
    };

    const onAbort = () => {
      if (settled || cancelled) return;
      cancelled = true;
      try { fs.writeFileSync(cancelMarker, 'cancel\n'); } catch (e) { /* ignore */ }
      if (!childExited) {
        graceTimer = setTimeout(() => {
          if (!childExited) killProcessGroup(child.pid);
        }, 2000);
        if (typeof graceTimer.unref === 'function') graceTimer.unref();
      }
    };

    const finish = (err, result) => {
      if (settled) return;
      settled = true;
      childExited = true;
      try {
        if (typeof onProgress === 'function') {
          readProgress();
          // Flush any final line without trailing newline.
          if (pendingText.trim()) {
            dispatchLine(pendingText);
            pendingText = '';
          }
        }
      } catch (e) { /* ignore */ }
      cleanup();
      if (err) {
        reject(err);
      } else {
        resolve(result);
      }
    };

    child.stdout.on('data', (d) => outChunks.push(d));
    child.stderr.on('data', (d) => errChunks.push(d));
    child.stdin.on('error', () => {});
    child.on('error', (err) => {
      finish(new Error(`failed to spawn TSX bridge: ${err.message}`));
    });
    child.on('close', (code, signal) => {
      if (settled) return;
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      if (graceTimer) { clearTimeout(graceTimer); graceTimer = null; }
      if (typeof onProgress === 'function') {
        try {
          readProgress();
          if (pendingText.trim()) {
            dispatchLine(pendingText);
            pendingText = '';
          }
        } catch (e) { /* ignore */ }
      }
      const stdout = Buffer.concat(outChunks).toString('utf8').trim();
      const stderr = Buffer.concat(errChunks).toString('utf8').trim();
      let result = null;
      if (stdout) {
        try { result = JSON.parse(stdout); } catch (e) { result = null; }
      }
      if (cancelled || (result && result.cancelled)) {
        const msg = (result && result.error) || 'render cancelled';
        finish(abortError(msg));
        return;
      }
      if (code !== 0 || !result || result.ok !== true) {
        const msg = (result && result.error) || stderr || stdout
          || `TSX bridge ${command} failed (exit ${code === null ? signal : code})`;
        const err = new Error(`TSX bridge ${command} failed: ${msg}`);
        err.code = 'ERR_TSX_BRIDGE';
        err.status = code;
        err.stdout = stdout;
        err.stderr = stderr;
        finish(err);
        return;
      }
      // Guarantee final progress: 1 / renderedFrames == totalFrames call.
      if (typeof onProgress === 'function') {
        const total = Number(result.frames) || totalFromProgress || lastRendered;
        if (total > 0) {
          if (lastRendered < total || lastProgress < 1) {
            report(total, total, true);
          } else {
            // Always emit one explicit final completion event.
            try {
              onProgress({
                renderedFrames: total,
                encodedFrames: total,
                progress: 1,
                totalFrames: total,
              });
            } catch (e) { /* ignore */ }
          }
        }
      }
      finish(null, result);
    });

    if (cancelSignal && typeof cancelSignal.addEventListener === 'function') {
      cancelSignal.addEventListener('abort', onAbort, { once: true });
    }
    if (typeof onProgress === 'function') {
      try {
        onProgress({ renderedFrames: 0, encodedFrames: 0, progress: 0 });
      } catch (e) { /* ignore */ }
      pollTimer = setInterval(() => {
        try { readProgress(); } catch (e) { /* ignore */ }
      }, 150);
      if (typeof pollTimer.unref === 'function') pollTimer.unref();
    }

    try {
      child.stdin.end(JSON.stringify(request));
    } catch (err) {
      killProcessGroup(child.pid);
      finish(err);
      return;
    }
    if (cancelSignal && cancelSignal.aborted) onAbort();
  });
}

module.exports = {
  DEFAULT_BRIDGE,
  ROOT,
  bridgePath,
  bridgeExplicitEnv,
  bridgeExists,
  abortError,
  normalizeComposition,
  callBridge,
  compositionsBridge,
  renderMediaBridge,
  killProcessGroup,
};
