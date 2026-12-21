import {playbackState} from './remotion_math.mjs';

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
    end: trim + (period ?? length),
    wrap: props.loop ? trim : null,
    step: () => typeof rate === 'number' ? props.__step() * rate :
      playbackState(elapsed + props.__step(), rate, period, behavior).position - clock.position,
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
