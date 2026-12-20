'use strict';

/**
 * Deterministic frame-range partitioning shared by the Lambda and Cloud Run
 * control planes (mirrors the Remotion Lambda model: a render's frame range is
 * split into N chunks of ~framesPerLambda frames, one worker invocation per
 * chunk, with balanced chunk sizes so no chunk is empty).
 *
 * Deterministic rule (documented in both package READMEs):
 *   len        = end - start                 (half-open frame range [start, end))
 *   chunkCount = ceil(len / framesPerLambda)
 *   base       = floor(len / chunkCount)
 *   remainder  = len % chunkCount
 *   chunk i    = base + (i < remainder ? 1 : 0) contiguous frames
 * Chunk boundaries are therefore a pure function of (start, end, framesPerLambda).
 */

function splitFrameRange({ start = 0, end, framesPerLambda }) {
  if (!Number.isInteger(start) || start < 0) throw new Error(`frameRange start must be a non-negative integer (got ${start})`);
  if (!Number.isInteger(end)) throw new Error(`frameRange end must be an integer (got ${end})`);
  if (end <= start) throw new Error(`frameRange must be non-empty: start (${start}) must be less than end (${end})`);
  if (!Number.isInteger(framesPerLambda) || framesPerLambda < 1) {
    throw new Error(`framesPerLambda must be a positive integer (got ${framesPerLambda})`);
  }
  const len = end - start;
  const chunkCount = Math.ceil(len / framesPerLambda);
  const base = Math.floor(len / chunkCount);
  const remainder = len % chunkCount;
  const chunks = [];
  let cursor = start;
  for (let i = 0; i < chunkCount; i++) {
    const size = base + (i < remainder ? 1 : 0);
    const chunkStart = cursor;
    const chunkEnd = cursor + size;
    chunks.push({ index: i, start: chunkStart, end: chunkEnd, frames: size });
    cursor = chunkEnd;
  }
  return chunks;
}

/**
 * Validate + normalise a Remotion-style frameRange ([start, end], half-open)
 * against the composition duration. `end` is clamped to durationInFrames.
 * Throws for empty/inverted/out-of-range ranges (matching Remotion's
 * "frameRange must be non-empty" behaviour).
 */
function resolveFrameRange({ frameRange, durationInFrames }) {
  if (!Number.isInteger(durationInFrames) || durationInFrames < 1) {
    throw new Error(`durationInFrames must be a positive integer (got ${durationInFrames})`);
  }
  if (frameRange === undefined || frameRange === null) return [0, durationInFrames];
  if (!Array.isArray(frameRange) || frameRange.length !== 2) {
    throw new Error(`frameRange must be a two-element array [start, end] (got ${JSON.stringify(frameRange)})`);
  }
  const [rawStart, rawEnd] = frameRange;
  if (!Number.isInteger(rawStart) || !Number.isInteger(rawEnd)) {
    throw new Error(`frameRange entries must be integers (got ${JSON.stringify(frameRange)})`);
  }
  if (rawStart < 0) throw new Error(`frameRange start must be >= 0 (got ${rawStart})`);
  if (rawEnd <= rawStart) throw new Error(`frameRange must be non-empty: start (${rawStart}) must be less than end (${rawEnd})`);
  const start = Math.min(rawStart, durationInFrames);
  const end = Math.min(rawEnd, durationInFrames);
  if (start >= end) {
    throw new Error(`frameRange ${JSON.stringify(frameRange)} is empty after clamping to duration ${durationInFrames} frames`);
  }
  return [start, end];
}

module.exports = {
  splitFrameRange,
  resolveFrameRange,
};
