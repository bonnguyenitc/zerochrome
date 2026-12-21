import {playbackState, playbackSegments} from './remotion_math.mjs';

// A single output frame may span several local loop passes or callback
// intervals. Map the entire interval through each sequence, lazily for audio.
export function audioClock(parent, {from = 0, rate = 1, duration = Infinity, trim = 0,
  period = null, behavior = 'repeat', times = Infinity}) {
  return () => {
    const ranges = [];
    for (const input of parent()) {
      const begin = Math.max(input.from, input.from + (from - input.source) / input.rate);
      if (begin >= input.end) continue;
      const local = {from:begin, end:input.end, source:Math.max(0, input.source - from), rate:input.rate};
      for (const part of playbackSegments(local, rate, period, behavior)) {
        if (part.iteration >= times || part.sourceFrame >= duration) continue;
        const end = Math.min(part.end, part.from + (duration - part.sourceFrame) / part.rate);
        if (end > part.from) ranges.push({
          from:part.from, end, source:trim + part.sourceFrame, rate:part.rate,
        });
      }
    }
    return ranges;
  };
}

// All authored ranges use composition frames. Only the decoder converts the
// resulting fractional source time to a frame index or a sample position.
export function mediaTime(props, sourceDuration = Infinity) {
  if (props.hidden) return null;
  if (props.startFrom != null && props.trimBefore != null) {
    throw new Error('Set either startFrom or trimBefore, not both');
  }
  if (props.endAt != null && props.trimAfter != null) {
    throw new Error('Set either endAt or trimAfter, not both');
  }
  if (props.loopBehavior != null && props.loopVolumeCurveBehavior != null) {
    throw new Error('Set only one of loopBehavior and loopVolumeCurveBehavior');
  }
  const from = props.from ?? 0;
  const trim = props.trimBefore ?? props.startFrom ?? 0;
  const end = props.trimAfter ?? props.endAt ?? Infinity;
  const duration = props.durationInFrames ?? Infinity;
  if (!Number.isFinite(from) || !Number.isFinite(trim) || trim < 0 ||
      typeof end !== 'number' || !(end > trim) || typeof duration !== 'number' || !(duration > 0)) {
    throw new Error('Invalid media range. Check from, trimBefore, trimAfter/endAt and durationInFrames');
  }
  const elapsed = props.__localFrame - from;
  if (elapsed < 0) return null;
  const length = Math.min(duration, end - trim);
  const period = props.loop ? Math.min(length, sourceDuration - trim) : null;
  if (period != null && period <= 0) return null;
  const rate = props.playbackRate ?? 1;
  const behavior = props.loopBehavior ?? props.loopVolumeCurveBehavior ?? 'repeat';
  const clock = playbackState(elapsed, rate, period, behavior);
  if (!props.loop && clock.position >= length) return null;
  if (props.freeze != null && !Number.isFinite(props.freeze)) throw new Error('Invalid media freeze frame');
  return {
    frame: props.freeze ?? (trim + clock.sourceFrame),
    callbackFrame: clock.callbackFrame,
    windows: audioClock(props.__audioClock, {from, rate, period, behavior, trim,
      duration:Math.min(length, sourceDuration - trim)}),
  };
}

// Seek by presentation timestamp, not by the number of decoded frames.
// Pre-decoded PPM folders have no timestamps and use the composition FPS.
export function videoIndex(video, frame, fps) {
  if (!video.times) return Math.max(0, Math.min(video.totalFrames - 1, Math.floor(frame)));
  const time = frame / fps;
  let lo = 0;
  let hi = video.times.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (video.times[mid] <= time + 1e-9) lo = mid + 1;
    else hi = mid;
  }
  return Math.max(0, lo - 1);
}

// AnimatedImage selects the nearest timestamp (later on a tie), while
// Video holds the preceding frame. At the exact end a cleared animation
// still displays its final frame, as in Remotion's decode-image.js.
export function animatedImageIndex(video, frame, fps, behavior, intrinsicLoop) {
  if (intrinsicLoop) {
    const {trimBefore = 0, playbackRate = 1, freeze} = intrinsicLoop;
    // Keep fractional end times. Rounding the period up can send the
    // decoder through time zero before the trimmed loop restarts.
    const period = video.seconds * fps - trimBefore;
    if (!Number.isFinite(trimBefore) || trimBefore < 0 || period <= 0) {
      throw new Error('AnimatedImage trimBefore must leave frames to loop');
    }
    if (freeze != null && !Number.isFinite(freeze)) throw new Error('Invalid AnimatedImage freeze frame');
    const clock = playbackState(frame,playbackRate,period,behavior==='extend' ? 'extend' : 'repeat');
    frame = freeze ?? (trimBefore + clock.sourceFrame);
  }
  const elapsed = frame / fps;
  if (behavior === 'clear-after-finish' && elapsed > video.seconds) return null;
  const time = behavior === 'clear-after-finish' || behavior === 'pause-after-finish'
    ? Math.min(elapsed, video.seconds) : elapsed % video.seconds;
  const i = videoIndex(video,time,1);
  const next = video.times[i+1];
  return next != null && Math.abs(next-time) <= Math.abs(video.times[i]-time) ? i+1 : i;
}
