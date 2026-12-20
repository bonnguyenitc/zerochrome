// @remotion-rattle/player -- React <Player>, <Thumbnail> and <Still> wrappers.
//
// The React layer mounts one <rattle-player> element per component instance
// and syncs props imperatively, so live `inputProps` mutations re-render the
// current frame WITHOUT remounting the element or resetting the playhead.

import * as React from 'react';
import { RattlePlayerElement } from './rattle-player.mjs';

const PLAYER_PROPS_INIT = {
  wasmUrl: undefined,
  width: undefined,
  height: undefined,
  fps: undefined,
  durationInFrames: undefined,
  compositionId: undefined,
  scene: undefined,
  component: undefined,
  inputProps: undefined,
  defaultProps: undefined,
  loop: true,
  muted: false,
  volume: 1,
  playbackRate: 1,
  autoPlay: false,
  autoSize: true,
  frame: undefined,
  forceBackend: undefined,
};

const EVENT_PROPS = {
  frameupdate: 'onFrameUpdate',
  seeked: 'onSeeked',
  ended: 'onEnded',
  play: 'onPlay',
  pause: 'onPause',
  error: 'onError',
  resize: 'onResize',
  ratechange: 'onRateChange',
  ready: 'onReady',
};

function makeHandle(elRef) {
  const sub = (type, cb) => {
    const el = elRef.current;
    if (!el) return () => {};
    el.addEventListener(type, cb);
    return () => el.removeEventListener(type, cb);
  };
  const call = (method, ...args) => {
    const el = elRef.current;
    if (!el) return undefined;
    return el[method]?.(...args);
  };
  return {
    play: () => call('play'),
    pause: () => call('pause'),
    toggle: () => call('toggle'),
    seekTo: (f) => call('seekTo', f),
    setVolume: (v) => call('setVolume', v),
    getVolume: () => call('getVolume'),
    setPlaybackRate: (r) => call('setPlaybackRate', r),
    getPlaybackRate: () => call('getPlaybackRate'),
    requestFullscreen: () => call('requestFullscreen'),
    exitFullscreen: () => call('exitFullscreen'),
    getCurrentFrame: () => call('getCurrentFrame'),
    isPlaying: () => call('isPlaying'),
    getVideoConfig: () => call('getVideoConfig'),
    setInputProps: (p) => call('setInputProps', p),
    renderFrameNow: (f, opts) => call('renderFrameNow', f, opts),
    uploadTexture: (...a) => call('uploadTexture', ...a),
    loadTexture: (...a) => call('loadTexture', ...a),
    readPixels: () => call('readPixels'),
    getPixel: (x, y) => call('getPixel', x, y),
    getFrameHash: () => call('getFrameHash'),
    getCanvasHash: () => call('getCanvasHash'),
    canvasIsNonBlank: () => call('canvasIsNonBlank'),
    getBackend: () => call('getBackend'),
    getBackendInfo: () => call('getBackendInfo'),
    getAudioInfo: () => call('getAudioInfo'),
    getLastResize: () => call('getLastResize'),
    addEventListener: (type, cb) => {
      const el = elRef.current;
      if (!el) return undefined;
      el.addEventListener(type, cb);
      return () => el.removeEventListener(type, cb);
    },
    removeEventListener: (type, cb) => {
      elRef.current?.removeEventListener(type, cb);
    },
    on: (type, cb) => {
      const el = elRef.current;
      if (!el) return () => {};
      return el.on(type, cb);
    },
    get element() {
      return elRef.current;
    },
    get backendUsed() {
      return elRef.current?.backendUsed ?? 'none';
    },
  };
}

export const Player = React.forwardRef(function Player(props, forwardedRef) {
  const {
    component,
    scene,
    composition,
    inputProps,
    defaultProps,
    width,
    height,
    fps,
    durationInFrames,
    compositionId,
    wasmUrl,
    loop = true,
    muted = false,
    volume = 1,
    playbackRate = 1,
    autoPlay = false,
    controls = false,
    autoSize = true,
    frame,
    clickToPlay = false,
    spaceKeyToPlayOrPause = false,
    initiallyMuted = false,
    forceBackend,
    style,
    className,
    onFrameUpdate,
    onSeeked,
    onEnded,
    onPlay,
    onPause,
    onError,
    onResize,
    onRateChange,
    onReady,
    ...rest
  } = props;

  const containerRef = React.useRef(null);
  const elRef = React.useRef(null);
  const handlersRef = React.useRef({});
  handlersRef.current = {
    onFrameUpdate,
    onSeeked,
    onEnded,
    onPlay,
    onPause,
    onError,
    onResize,
    onRateChange,
    onReady,
  };
  const prevFrameRef = React.useRef(undefined);
  const handleRef = React.useRef(null);
  if (!handleRef.current) handleRef.current = makeHandle(elRef);
  React.useImperativeHandle(forwardedRef, () => handleRef.current, []);

  // Mount once: create the custom element and attach it.
  React.useLayoutEffect(() => {
    const container = containerRef.current;
    if (!container) return undefined;
    let el = elRef.current;
    if (!el) {
      el = document.createElement('rattle-player');
      el.style.display = 'block';
      elRef.current = el;
      container.appendChild(el);
    }
    const subs = [];
    for (const [type, propName] of Object.entries(EVENT_PROPS)) {
      const handler = (ev) => {
        const fn = handlersRef.current[propName];
        if (typeof fn === 'function') fn(ev.detail ?? ev);
      };
      el.addEventListener(type, handler);
      subs.push([type, handler]);
    }
    const onContainerClick = () => {
      if (clickToPlay) el.toggle();
    };
    const onKey = (ev) => {
      if (!spaceKeyToPlayOrPause) return;
      if (ev.code === 'Space' || ev.key === ' ') {
        if (ev.target && ['INPUT', 'TEXTAREA', 'BUTTON'].includes(ev.target.tagName)) return;
        ev.preventDefault();
        el.toggle();
      }
    };
    if (clickToPlay) container.addEventListener('click', onContainerClick);
    if (spaceKeyToPlayOrPause) window.addEventListener('keydown', onKey);
    return () => {
      container.removeEventListener('click', onContainerClick);
      window.removeEventListener('keydown', onKey);
      for (const [type, handler] of subs) el.removeEventListener(type, handler);
      try {
        el.dispose();
      } catch {}
      if (el.parentNode) el.parentNode.removeChild(el);
      elRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Sync props on every render (live mutations update the existing element).
  React.useLayoutEffect(() => {
    const el = elRef.current;
    if (!el) return;
    const patch = {};
    if (component !== undefined) patch.component = component;
    if (composition !== undefined) {
      if (typeof composition === 'function') patch.component = composition;
      else if (composition && Array.isArray(composition.ops)) patch.scene = composition;
      else if (composition && typeof composition === 'object') {
        if (composition.component) patch.component = composition.component;
        if (composition.scene) patch.scene = composition.scene;
        if (composition.width !== undefined) patch.width = composition.width;
        if (composition.height !== undefined) patch.height = composition.height;
        if (composition.fps !== undefined) patch.fps = composition.fps;
        if (composition.durationInFrames !== undefined) patch.durationInFrames = composition.durationInFrames;
      }
    }
    if (scene !== undefined) patch.scene = scene;
    if (width !== undefined) patch.width = width;
    if (height !== undefined) patch.height = height;
    if (fps !== undefined) patch.fps = fps;
    if (durationInFrames !== undefined) patch.durationInFrames = durationInFrames;
    if (compositionId !== undefined) patch.compositionId = compositionId;
    if (wasmUrl !== undefined) patch.wasmUrl = wasmUrl;
    if (inputProps !== undefined) patch.inputProps = inputProps;
    if (defaultProps !== undefined) patch.defaultProps = defaultProps;
    patch.loop = loop;
    patch.muted = muted || initiallyMuted;
    patch.volume = volume;
    patch.playbackRate = playbackRate;
    patch.autoSize = autoSize;
    patch.forceBackend = forceBackend;
    el.configure(patch);
    if (autoPlay && !el.isPlaying()) {
      // only start when engine can play; element queues play()
      el.play();
    }
    if (frame !== undefined && frame !== prevFrameRef.current) {
      prevFrameRef.current = frame;
      el.frame = frame;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  });

  // Handle initiallyMuted / muted changes explicitly (custom element property).
  React.useLayoutEffect(() => {
    const el = elRef.current;
    if (!el) return;
    el.muted = !!(muted || initiallyMuted);
  }, [muted, initiallyMuted]);

  const containerStyle = {
    position: 'relative',
    display: 'inline-block',
    width: '100%',
    ...style,
  };

  return React.createElement('div', {
    ref: containerRef,
    className,
    style: containerStyle,
    'data-rattle-player': 'true',
    ...rest,
  });
});

export const Thumbnail = React.forwardRef(function Thumbnail(props, ref) {
  const { frame = 0, style, ...rest } = props;
  return React.createElement(Player, {
    ...rest,
    ref,
    frame,
    autoPlay: false,
    controls: false,
    clickToPlay: false,
    spaceKeyToPlayOrPause: false,
    loop: false,
    style: { pointerEvents: 'none', ...(style ?? {}) },
  });
});

export const Still = Thumbnail;

export { RattlePlayerElement };
export default Player;
