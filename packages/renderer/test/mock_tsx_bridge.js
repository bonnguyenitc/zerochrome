#!/usr/bin/env node
'use strict';
/**
 * Deterministic mock of the Tier A TSX compiler bridge protocol
 * (tools/tsx_compiler/src/sdk_bridge_cli.mjs) for unit tests.
 *
 * Env knobs:
 *   MOCK_LOG           append JSONL request log to this path
 *   MOCK_DELAY_MS      delay per progress step (default 40)
 *   MOCK_STEPS         number of progress steps (default 3)
 *   MOCK_IGNORE_CANCEL ignore `${progressFile}.cancel` (for SIGKILL tests)
 *   MOCK_FAIL_RENDER   force render-media failure
 */

const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');

const subcommand = process.argv[2];

function finish(payload, code) {
  const text = JSON.stringify(payload) + '\n';
  process.stdout.write(text, () => process.exit(code));
}

function readStdin() {
  return new Promise((resolve, reject) => {
    const chunks = [];
    process.stdin.on('data', (c) => chunks.push(c));
    process.stdin.on('end', () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}'));
      } catch (err) {
        reject(err);
      }
    });
    process.stdin.on('error', reject);
  });
}

function logRequest(request) {
  const logPath = process.env.MOCK_LOG;
  if (!logPath) return;
  try {
    fs.appendFileSync(logPath, JSON.stringify({ subcommand, request, pid: process.pid }) + '\n');
  } catch (e) { /* ignore */ }
}

function compositionList(inputProps) {
  const props = inputProps && typeof inputProps === 'object' ? inputProps : {};
  const scale = Number(props.scale || 1) || 1;
  const comps = [
    {
      id: 'HelloSpring',
      width: 160 * scale,
      height: 90,
      fps: 30,
      durationInFrames: 6,
      defaultProps: { greeting: 'hello', scale: 1 },
      propsSchema: { type: 'object', properties: { greeting: { type: 'string' } } },
      folder: 'fixtures',
      isStill: false,
    },
    {
      id: 'StillCard',
      width: 120,
      height: 60,
      fps: 30,
      durationInFrames: 1,
      defaultProps: {},
      isStill: true,
    },
  ];
  return comps;
}

async function main() {
  let req;
  try {
    req = await readStdin();
  } catch (err) {
    finish({ ok: false, error: `invalid stdin JSON: ${err.message}` }, 2);
    return;
  }
  logRequest(req);

  if (subcommand === 'compositions') {
    if (String(req.entry || '').includes('bad')) {
      finish({ ok: false, error: 'mock compositions failure' }, 1);
      return;
    }
    const comps = compositionList(req.inputProps);
    finish({
      ok: true,
      compositions: comps,
      entry: req.entry,
      sha256: crypto.createHash('sha256').update(String(req.entry || '')).digest('hex'),
    }, 0);
    return;
  }

  if (subcommand === 'render-media') {
    if (process.env.MOCK_FAIL_RENDER === '1' || String(req.entry || '').includes('failrender')) {
      setTimeout(() => finish({ ok: false, error: 'mock render failure' }, 1), 20);
      return;
    }
    const progressFile = req.progressFile;
    const cancelMarker = progressFile ? `${progressFile}.cancel` : null;
    const frameRange = Array.isArray(req.frameRange) ? req.frameRange : null;
    const totalFrames = frameRange ? Math.max(1, frameRange[1] - frameRange[0]) : 6;
    const width = 160;
    const height = 90;
    const fps = 30;
    const steps = Math.max(1, Number(process.env.MOCK_STEPS || 3) || 3);
    const delayMs = Math.max(1, Number(process.env.MOCK_DELAY_MS || 40) || 40);
    const ignoreCancel = process.env.MOCK_IGNORE_CANCEL === '1';

    const appendProgress = (obj) => {
      if (!progressFile) return;
      try {
        fs.appendFileSync(progressFile, JSON.stringify(obj) + '\n');
      } catch (e) { /* ignore */ }
    };
    const cancelled = () => {
      if (!cancelMarker || ignoreCancel) return false;
      try { return fs.existsSync(cancelMarker); } catch (e) { return false; }
    };

    let step = 0;
    const tick = () => {
      if (cancelled()) {
        finish({ ok: false, cancelled: true, error: 'render cancelled' }, 2);
        return;
      }
      step += 1;
      if (step < steps) {
        const rf = Math.max(1, Math.min(totalFrames, Math.round((totalFrames * step) / steps)));
        appendProgress({ renderedFrames: rf, totalFrames });
        setTimeout(tick, delayMs);
        return;
      }
      appendProgress({ renderedFrames: totalFrames, totalFrames, done: true });
      if (cancelled()) {
        finish({ ok: false, cancelled: true, error: 'render cancelled' }, 2);
        return;
      }
      // Produce a real tiny MP4 using ffmpeg lavfi color source.
      const outMp4 = req.outMp4;
      fs.mkdirSync(path.dirname(outMp4), { recursive: true });
      const ff = spawnSync('ffmpeg', [
        '-nostdin', '-y', '-loglevel', 'error',
        '-f', 'lavfi', '-i', `color=c=0x3366cc:s=${width}x${height}:r=${fps}`,
        '-frames:v', String(totalFrames),
        '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
        '-an', outMp4,
      ], { encoding: 'utf8' });
      if (ff.status !== 0 || !fs.existsSync(outMp4)) {
        finish({ ok: false, error: `mock ffmpeg failed: ${(ff.stderr || '').trim()}` }, 1);
        return;
      }
      const sha256 = crypto.createHash('sha256').update(fs.readFileSync(outMp4)).digest('hex');
      finish({
        ok: true,
        outMp4,
        width,
        height,
        fps,
        frames: totalFrames,
        sha256,
      }, 0);
    };
    // Give renderer a chance to install timers/signal listeners before first progress.
    setTimeout(tick, Math.min(30, delayMs));
    return;
  }

  finish({ ok: false, error: `unknown subcommand: ${subcommand}` }, 2);
}

main().catch((err) => {
  finish({ ok: false, error: `mock bridge crashed: ${err && err.message ? err.message : err}` }, 1);
});
