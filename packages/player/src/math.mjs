// @remotion-rattle/player -- exact ports of official Remotion JS math.
//
// Sources (read from remotion/dist/cjs at build time):
//   random.js          -> random / mulberry32 / hashCode
//   bezier.js          -> bezier (Newton + binary subdivision solver)
//   easing.js          -> Easing class
//   spring/index.js    -> spring
//   spring/spring-utils.js -> springCalculation / advance
//   spring/measure-spring.js -> measureSpring
//   interpolate.js     -> interpolate (numeric ranges)
//
// Goal: spring()/interpolate()/random()/Easing produce values matching the
// official Remotion CJS modules to within < 1e-6 (verified by test_player_p2.mjs).

// ---------------------------------------------------------------------------
// random (Mulberry32)
// ---------------------------------------------------------------------------
function mulberry32(a) {
  let t = a + 0x6d2b79f5;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
}

function hashCode(str) {
  let i = 0;
  let chr = 0;
  let hash = 0;
  for (i = 0; i < str.length; i++) {
    chr = str.charCodeAt(i);
    hash = (hash << 5) - hash + chr;
    hash |= 0;
  }
  return hash;
}

export const random = (seed, dummy) => {
  if (dummy !== undefined) {
    throw new TypeError('random() takes only one argument');
  }
  if (seed === null) {
    return Math.random();
  }
  if (typeof seed === 'string') {
    return mulberry32(hashCode(seed));
  }
  if (typeof seed === 'number') {
    return mulberry32(seed * 10000000000);
  }
  throw new Error('random() argument must be a number or a string');
};

// ---------------------------------------------------------------------------
// bezier (port of remotion/dist/cjs/bezier.js)
// ---------------------------------------------------------------------------
const NEWTON_ITERATIONS = 4;
const NEWTON_MIN_SLOPE = 0.001;
const SUBDIVISION_PRECISION = 0.0000001;
const SUBDIVISION_MAX_ITERATIONS = 10;
const kSplineTableSize = 11;
const kSampleStepSize = 1.0 / (kSplineTableSize - 1.0);

function bez_a(aA1, aA2) {
  return 1.0 - 3.0 * aA2 + 3.0 * aA1;
}
function bez_b(aA1, aA2) {
  return 3.0 * aA2 - 6.0 * aA1;
}
function bez_c(aA1) {
  return 3.0 * aA1;
}
function calcBezier(aT, aA1, aA2) {
  return ((bez_a(aA1, aA2) * aT + bez_b(aA1, aA2)) * aT + bez_c(aA1)) * aT;
}
function getSlope(aT, aA1, aA2) {
  return 3.0 * bez_a(aA1, aA2) * aT * aT + 2.0 * bez_b(aA1, aA2) * aT + bez_c(aA1);
}
function binarySubdivide({ aX, _aA, _aB, mX1, mX2 }) {
  let currentX;
  let currentT;
  let i = 0;
  let aA = _aA;
  let aB = _aB;
  do {
    currentT = aA + (aB - aA) / 2.0;
    currentX = calcBezier(currentT, mX1, mX2) - aX;
    if (currentX > 0.0) {
      aB = currentT;
    } else {
      aA = currentT;
    }
  } while (Math.abs(currentX) > SUBDIVISION_PRECISION && ++i < SUBDIVISION_MAX_ITERATIONS);
  return currentT;
}
function newtonRaphsonIterate(aX, _aGuessT, mX1, mX2) {
  let aGuessT = _aGuessT;
  for (let i = 0; i < NEWTON_ITERATIONS; ++i) {
    const currentSlope = getSlope(aGuessT, mX1, mX2);
    if (currentSlope === 0.0) {
      return aGuessT;
    }
    const currentX = calcBezier(aGuessT, mX1, mX2) - aX;
    aGuessT -= currentX / currentSlope;
  }
  return aGuessT;
}

export function bezier(mX1, mY1, mX2, mY2) {
  if (!(mX1 >= 0 && mX1 <= 1 && mX2 >= 0 && mX2 <= 1)) {
    throw new Error('bezier x values must be in [0, 1] range');
  }
  const sampleValues = new Float32Array(kSplineTableSize);
  if (mX1 !== mY1 || mX2 !== mY2) {
    for (let i = 0; i < kSplineTableSize; ++i) {
      sampleValues[i] = calcBezier(i * kSampleStepSize, mX1, mX2);
    }
  }
  function getTForX(aX) {
    let intervalStart = 0.0;
    let currentSample = 1;
    const lastSample = kSplineTableSize - 1;
    for (; currentSample !== lastSample && sampleValues[currentSample] <= aX; ++currentSample) {
      intervalStart += kSampleStepSize;
    }
    --currentSample;
    const dist =
      (aX - sampleValues[currentSample]) / (sampleValues[currentSample + 1] - sampleValues[currentSample]);
    const guessForT = intervalStart + dist * kSampleStepSize;
    const initialSlope = getSlope(guessForT, mX1, mX2);
    if (initialSlope >= NEWTON_MIN_SLOPE) {
      return newtonRaphsonIterate(aX, guessForT, mX1, mX2);
    }
    if (initialSlope === 0.0) {
      return guessForT;
    }
    return binarySubdivide({
      aX,
      _aA: intervalStart,
      _aB: intervalStart + kSampleStepSize,
      mX1,
      mX2,
    });
  }
  return function (x) {
    const clampedX = Math.min(1, Math.max(0, x));
    if (mX1 === mY1 && mX2 === mY2) {
      return clampedX;
    }
    if (clampedX === 0) {
      return 0;
    }
    if (clampedX === 1) {
      return 1;
    }
    return calcBezier(getTForX(clampedX), mY1, mY2);
  };
}

// ---------------------------------------------------------------------------
// spring (port of remotion/dist/cjs/spring/*)
// ---------------------------------------------------------------------------
const defaultSpringConfig = {
  damping: 10,
  mass: 1,
  stiffness: 100,
  overshootClamping: false,
};

const springAdvanceCache = {};
function advance({ animation, now, config }) {
  const { toValue, lastTimestamp, current, velocity } = animation;
  const deltaTime = Math.min(now - lastTimestamp, 64);
  if (config.damping <= 0) {
    throw new Error(
      'Spring damping must be greater than 0, otherwise the spring() animation will never end, causing an infinite loop.'
    );
  }
  const c = config.damping;
  const m = config.mass;
  const k = config.stiffness;
  const cacheKey = [toValue, lastTimestamp, current, velocity, c, m, k, now].join('-');
  if (springAdvanceCache[cacheKey]) {
    return springAdvanceCache[cacheKey];
  }
  const v0 = -velocity;
  const x0 = toValue - current;
  const zeta = c / (2 * Math.sqrt(k * m));
  const omega0 = Math.sqrt(k / m);
  const omega1 = omega0 * Math.sqrt(1 - zeta ** 2);
  const t = deltaTime / 1000;
  const sin1 = Math.sin(omega1 * t);
  const cos1 = Math.cos(omega1 * t);
  const underDampedEnvelope = Math.exp(-zeta * omega0 * t);
  const underDampedFrag1 =
    underDampedEnvelope * (sin1 * ((v0 + zeta * omega0 * x0) / omega1) + x0 * cos1);
  const underDampedPosition = toValue - underDampedFrag1;
  const underDampedVelocity =
    zeta * omega0 * underDampedFrag1 -
    underDampedEnvelope * (cos1 * (v0 + zeta * omega0 * x0) - omega1 * x0 * sin1);
  const criticallyDampedEnvelope = Math.exp(-omega0 * t);
  const criticallyDampedPosition = toValue - criticallyDampedEnvelope * (x0 + (v0 + omega0 * x0) * t);
  const criticallyDampedVelocity =
    criticallyDampedEnvelope * (v0 * (t * omega0 - 1) + t * x0 * omega0 * omega0);
  const animationNode = {
    toValue,
    prevPosition: current,
    lastTimestamp: now,
    current: zeta < 1 ? underDampedPosition : criticallyDampedPosition,
    velocity: zeta < 1 ? underDampedVelocity : criticallyDampedVelocity,
  };
  springAdvanceCache[cacheKey] = animationNode;
  return animationNode;
}

const springCalculationCache = {};
export function springCalculation({ frame, fps, config = {} }) {
  const from = 0;
  const to = 1;
  const resolvedConfig = {
    damping: config.damping ?? defaultSpringConfig.damping,
    mass: config.mass ?? defaultSpringConfig.mass,
    stiffness: config.stiffness ?? defaultSpringConfig.stiffness,
    overshootClamping: config.overshootClamping ?? defaultSpringConfig.overshootClamping,
  };
  const configKey = [
    fps,
    resolvedConfig.damping,
    resolvedConfig.mass,
    resolvedConfig.overshootClamping,
    resolvedConfig.stiffness,
  ].join('-');
  const cacheKey = `${frame}-${configKey}`;
  if (springCalculationCache[cacheKey]) {
    return springCalculationCache[cacheKey];
  }
  const frameClamped = Math.max(0, frame);
  const previousFrame = Math.ceil(frameClamped) - 1;
  const previousAnimation =
    previousFrame >= 0 ? springCalculationCache[`${previousFrame}-${configKey}`] : undefined;
  let animation = previousAnimation ?? {
    lastTimestamp: 0,
    current: from,
    toValue: to,
    velocity: 0,
    prevPosition: 0,
  };
  const unevenRest = frameClamped % 1;
  const startFrame = previousAnimation ? previousFrame + 1 : 0;
  for (let f = startFrame; f <= Math.floor(frameClamped); f++) {
    const time = (f / fps) * 1000;
    animation = advance({ animation, now: time, config: resolvedConfig });
  }
  if (unevenRest > 0) {
    animation = advance({ animation, now: (frameClamped / fps) * 1000, config: resolvedConfig });
  }
  springCalculationCache[cacheKey] = animation;
  return animation;
}

const measureSpringCache = new Map();
export function measureSpring({ fps, config = {}, threshold = 0.005 }) {
  if (typeof threshold !== 'number') {
    throw new TypeError(`threshold must be a number, got ${threshold} of type ${typeof threshold}`);
  }
  if (threshold === 0) return Infinity;
  if (threshold === 1) return 0;
  if (isNaN(threshold)) throw new TypeError('Threshold is NaN');
  if (!Number.isFinite(threshold)) throw new TypeError('Threshold is not finite');
  if (threshold < 0) throw new TypeError('Threshold is below 0');
  const cacheKey = [
    fps,
    config.damping,
    config.mass,
    config.overshootClamping,
    config.stiffness,
    threshold,
  ].join('-');
  if (measureSpringCache.has(cacheKey)) return measureSpringCache.get(cacheKey);
  let frame = 0;
  let finishedFrame = 0;
  const calc = () => springCalculation({ fps, frame, config });
  let animation = calc();
  const calcDifference = () => Math.abs(animation.current - animation.toValue);
  let difference = calcDifference();
  while (difference >= threshold) {
    frame++;
    animation = calc();
    difference = calcDifference();
  }
  finishedFrame = frame;
  for (let i = 0; i < 20; i++) {
    frame++;
    animation = calc();
    difference = calcDifference();
    if (difference >= threshold) {
      i = 0;
      finishedFrame = frame + 1;
    }
  }
  measureSpringCache.set(cacheKey, finishedFrame);
  return finishedFrame;
}

// ---------------------------------------------------------------------------
// interpolate (numeric ranges; port of remotion/dist/cjs/interpolate.js)
// ---------------------------------------------------------------------------
const toSignedArea = (scale) => {
  if (scale === 0) return 0;
  return Math.sign(scale) * scale * scale;
};
const fromSignedArea = (area) => {
  if (area === 0) return 0;
  return Math.sign(area) * Math.sqrt(Math.abs(area));
};

function interpolateFunction(input, inputRange, outputRange, options) {
  const { extrapolateLeft, extrapolateRight, easing, output } = options;
  let result = input;
  const [inputMin, inputMax] = inputRange;
  const [outputMin, outputMax] = outputRange;
  if (result < inputMin) {
    if (extrapolateLeft === 'identity') return result;
    if (extrapolateLeft === 'clamp') result = inputMin;
    else if (extrapolateLeft === 'wrap') {
      const range = inputMax - inputMin;
      result = (((result - inputMin) % range) + range) % range + inputMin;
    } else if (extrapolateLeft === 'extend') {
      // noop
    }
  }
  if (result > inputMax) {
    if (extrapolateRight === 'identity') return result;
    if (extrapolateRight === 'clamp') result = inputMax;
    else if (extrapolateRight === 'wrap') {
      const range = inputMax - inputMin;
      result = (((result - inputMin) % range) + range) % range + inputMin;
    } else if (extrapolateRight === 'extend') {
      // noop
    }
  }
  if (outputMin === outputMax) return outputMin;
  result = (result - inputMin) / (inputMax - inputMin);
  result = easing(result);
  if (output === 'perceptual-scale') {
    const signedAreaMin = toSignedArea(outputMin);
    const signedAreaMax = toSignedArea(outputMax);
    result = fromSignedArea(result * (signedAreaMax - signedAreaMin) + signedAreaMin);
  } else {
    result = result * (outputMax - outputMin) + outputMin;
  }
  return result;
}

function findRange(input, inputRange) {
  let i;
  for (i = 1; i < inputRange.length - 1; ++i) {
    if (inputRange[i] >= input) break;
  }
  return i - 1;
}

const defaultEasing = (num) => num;
const resolveOutputOption = (output) => output ?? 'linear';
const shouldExtendRightForEasing = (easing) => easing.remotionShouldExtendRight === true;
const resolveEasingForSegment = ({ easing, segmentIndex }) => {
  if (easing === undefined) return defaultEasing;
  if (typeof easing === 'function') return easing;
  return easing[segmentIndex];
};
const interpolateSegment = ({
  input,
  inputRange,
  outputRange,
  easing,
  extrapolateLeft,
  extrapolateRight,
  output,
}) =>
  interpolateFunction(input, inputRange, outputRange, {
    easing,
    extrapolateLeft,
    extrapolateRight:
      input > inputRange[1] && extrapolateRight === 'clamp' && shouldExtendRightForEasing(easing)
        ? 'extend'
        : extrapolateRight,
    output,
  });
const getInputForInterpolation = ({ input, inputRange, options }) => {
  const posterizedInput =
    options?.posterize === undefined
      ? input
      : Math.floor(input / options.posterize) * options.posterize;
  const inputMin = inputRange[0];
  const inputMax = inputRange[inputRange.length - 1];
  if (
    inputRange.length === 1 ||
    !(
      (posterizedInput < inputMin && options?.extrapolateLeft === 'wrap') ||
      (posterizedInput > inputMax && options?.extrapolateRight === 'wrap')
    )
  ) {
    return posterizedInput;
  }
  const range = inputMax - inputMin;
  return (((posterizedInput - inputMin) % range) + range) % range + inputMin;
};
const interpolateNumber = ({ input, inputRange, outputRange, options }) => {
  const output = resolveOutputOption(options?.output);
  if (inputRange.length === 1) return outputRange[0];
  const easingOption = options?.easing;
  let extrapolateLeft = 'extend';
  if (options?.extrapolateLeft !== undefined) extrapolateLeft = options.extrapolateLeft;
  let extrapolateRight = 'extend';
  if (options?.extrapolateRight !== undefined) extrapolateRight = options.extrapolateRight;
  const resolvedInput = getInputForInterpolation({ input, inputRange, options: options ?? null });
  const range = findRange(resolvedInput, inputRange);
  const easing = resolveEasingForSegment({ easing: easingOption, segmentIndex: range });
  let result = interpolateSegment({
    input: resolvedInput,
    inputRange: [inputRange[range], inputRange[range + 1]],
    outputRange: [outputRange[range], outputRange[range + 1]],
    easing,
    extrapolateLeft,
    extrapolateRight,
    output,
  });
  for (let segmentIndex = 0; segmentIndex < range; segmentIndex++) {
    const previousEasing = resolveEasingForSegment({ easing: easingOption, segmentIndex });
    if (!shouldExtendRightForEasing(previousEasing)) continue;
    const previousSegmentEnd = inputRange[segmentIndex + 1];
    if (resolvedInput <= previousSegmentEnd) continue;
    const continuedSegmentValue = interpolateSegment({
      input: resolvedInput,
      inputRange: [inputRange[segmentIndex], previousSegmentEnd],
      outputRange: [outputRange[segmentIndex], outputRange[segmentIndex + 1]],
      easing: previousEasing,
      extrapolateLeft,
      extrapolateRight: 'extend',
      output,
    });
    result += continuedSegmentValue - outputRange[segmentIndex + 1];
  }
  return result;
};

export function interpolate(input, inputRange, outputRange, options) {
  if (typeof input === 'undefined') throw new Error('input can not be undefined');
  if (typeof inputRange === 'undefined') throw new Error('inputRange can not be undefined');
  if (typeof outputRange === 'undefined') throw new Error('outputRange can not be undefined');
  if (inputRange.length !== outputRange.length) {
    throw new Error(
      'inputRange (' + inputRange.length + ') and outputRange (' + outputRange.length + ') must have the same length'
    );
  }
  if (typeof input !== 'number') throw new TypeError('Cannot interpolate an input which is not a number');
  for (let i = 0; i < inputRange.length; i++) {
    if (!Number.isFinite(inputRange[i])) throw new Error('inputRange must be finite');
  }
  for (let i = 1; i < inputRange.length; i++) {
    if (inputRange[i] < inputRange[i - 1]) throw new Error('inputRange must be monotonically non-decreasing');
  }
  for (let i = 0; i < outputRange.length; i++) {
    if (!Number.isFinite(outputRange[i])) throw new Error('outputRange must be finite');
  }
  const easingOption = options?.easing;
  if (easingOption !== undefined && typeof easingOption !== 'function') {
    const expectedLength = inputRange.length - 1;
    if (easingOption.length !== expectedLength) {
      throw new Error(
        `When easing is an array, it must have one entry per segment between keyframes (length inputRange.length - 1 = ${expectedLength}), but got length ${easingOption.length}`
      );
    }
  }
  if (options?.posterize !== undefined) {
    if (typeof options.posterize !== 'number' || !Number.isFinite(options.posterize) || options.posterize <= 0) {
      throw new Error('posterize must be a positive finite number');
    }
  }
  return interpolateNumber({ input, inputRange, outputRange, options });
}

// ---------------------------------------------------------------------------
// Easing (port of remotion/dist/cjs/easing.js)
// ---------------------------------------------------------------------------
const clampUnit = (t) => Math.min(1, Math.max(0, t));
const springEasingDurationInFrames = 30;
let easeBezier = null;

export class Easing {
  static step0(n) {
    return n > 0 ? 1 : 0;
  }
  static step1(n) {
    return n >= 1 ? 1 : 0;
  }
  static linear(t) {
    return t;
  }
  static ease(t) {
    easeBezier ??= Easing.bezier(0.42, 0, 1, 1);
    return easeBezier(t);
  }
  static quad(t) {
    return t * t;
  }
  static cubic(t) {
    return t * t * t;
  }
  static poly(n) {
    return (t) => t ** n;
  }
  static sin(t) {
    return 1 - Math.cos((t * Math.PI) / 2);
  }
  static circle(t) {
    const u = clampUnit(t);
    return 1 - Math.sqrt(1 - u * u);
  }
  static exp(t) {
    return 2 ** (10 * (t - 1));
  }
  static elastic(bounciness = 1) {
    const p = bounciness * Math.PI;
    return (t) => 1 - Math.cos((t * Math.PI) / 2) ** 3 * Math.cos(t * p);
  }
  static back(s = 1.70158) {
    return (t) => t * t * ((s + 1) * t - s);
  }
  static spring({ allowTail = false, durationRestThreshold, ...config } = {}) {
    const easing = (t) => {
      if (t <= 0) return 0;
      if (!allowTail && t >= 1) return 1;
      if (allowTail) {
        return spring({
          fps: springEasingDurationInFrames,
          frame: t * measureSpring({ fps: springEasingDurationInFrames, config, threshold: durationRestThreshold }),
          config,
        });
      }
      return spring({
        fps: springEasingDurationInFrames,
        frame: t * springEasingDurationInFrames,
        config,
        durationInFrames: springEasingDurationInFrames,
        durationRestThreshold,
      });
    };
    return Object.assign(easing, { remotionShouldExtendRight: allowTail });
  }
  static bounce(t) {
    const u = clampUnit(t);
    if (u < 1 / 2.75) {
      return 7.5625 * u * u;
    }
    if (u < 2 / 2.75) {
      const t2_ = u - 1.5 / 2.75;
      return 7.5625 * t2_ * t2_ + 0.75;
    }
    if (u < 2.5 / 2.75) {
      const t2_ = u - 2.25 / 2.75;
      return 7.5625 * t2_ * t2_ + 0.9375;
    }
    const t2 = u - 2.625 / 2.75;
    return 7.5625 * t2 * t2 + 0.984375;
  }
  static bezier(x1, y1, x2, y2) {
    return bezier(x1, y1, x2, y2);
  }
  static in(easing) {
    return easing;
  }
  static out(easing) {
    return (t) => 1 - easing(1 - t);
  }
  static inOut(easing) {
    return (t) => {
      if (t < 0.5) return easing(t * 2) / 2;
      return 1 - easing((1 - t) * 2) / 2;
    };
  }
}

export function spring({
  frame: passedFrame,
  fps,
  config = {},
  from = 0,
  to = 1,
  durationInFrames: passedDurationInFrames,
  durationRestThreshold,
  delay = 0,
  reverse = false,
}) {
  if (passedDurationInFrames !== undefined && passedDurationInFrames <= 0) {
    throw new TypeError('durationInFrames must be greater than 0');
  }
  if (passedFrame < 0) {
    throw new Error(`frame must be non-negative, received ${passedFrame}`);
  }
  if (fps <= 0) throw new TypeError('fps must be greater than 0');
  const needsToCalculateNaturalDuration = reverse || typeof passedDurationInFrames !== 'undefined';
  const naturalDuration = needsToCalculateNaturalDuration
    ? measureSpring({ fps, config, threshold: durationRestThreshold })
    : undefined;
  const naturalDurationGetter = needsToCalculateNaturalDuration
    ? { get: () => naturalDuration }
    : {
        get: () => {
          throw new Error('did not calculate natural duration, this is an error with Remotion.');
        },
      };
  const reverseProcessed = reverse
    ? (passedDurationInFrames ?? naturalDurationGetter.get()) - passedFrame
    : passedFrame;
  const delayProcessed = reverseProcessed + (reverse ? delay : -delay);
  const durationProcessed =
    passedDurationInFrames === undefined
      ? delayProcessed
      : delayProcessed / (passedDurationInFrames / naturalDurationGetter.get());
  if (passedDurationInFrames && delayProcessed > passedDurationInFrames) {
    return to;
  }
  const spr = springCalculation({ fps, frame: durationProcessed, config });
  const inner = config.overshootClamping ? Math.min(spr.current, 1) : spr.current;
  const interpolated = from === 0 && to === 1 ? inner : interpolate(inner, [0, 1], [from, to]);
  return interpolated;
}
