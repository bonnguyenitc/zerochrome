// @remotion-rattle/player -- framework-agnostic <rattle-player> Web Component.
//
// Lightweight host with shadow DOM canvas; proxies the full PlayerRef API and
// reflects attributes <-> properties. Rich objects (scene, component,
// inputProps) are set through JS properties.

import { createPlayerCore } from './PlayerCore.mjs';

function defaultWasmUrl() {
  try {
    if (typeof import.meta !== 'undefined' && import.meta.url) {
      return new URL('../build/engine.wasm', import.meta.url).href;
    }
  } catch {}
  return '/build/engine.wasm';
}
const DEFAULT_WASM_URL = defaultWasmUrl();

const SHADOW_STYLE = `
:host {
  display: block;
  position: relative;
  line-height: 0;
  contain: layout style;
  background: #000;
  overflow: hidden;
}
canvas {
  display: block;
  width: 100%;
  height: auto;
  background: transparent;
}
canvas:focus { outline: none; }
`;

function boolAttr(v) {
  return v !== null && v !== undefined && v !== 'false' && v !== '0';
}

export class RattlePlayerElement extends HTMLElement {
  static get observedAttributes() {
    return [
      'wasm-url',
      'width',
      'height',
      'fps',
      'duration',
      'duration-in-frames',
      'frame',
      'autoplay',
      'loop',
      'muted',
      'playback-rate',
      'volume',
      'controls',
      'auto-size',
      'composition-id',
    ];
  }

  constructor() {
    super();
    this._shadow = this.attachShadow({ mode: 'open' });
    const style = document.createElement('style');
    style.textContent = SHADOW_STYLE;
    this._canvas = document.createElement('canvas');
    this._canvas.width = 1920;
    this._canvas.height = 1080;
    this._canvas.setAttribute('part', 'canvas');
    this._canvas.style.display = 'block';
    this._canvas.style.width = '100%';
    this._canvas.style.height = 'auto';
    this._shadow.append(style, this._canvas);

    this._engine = null;
    this._initPromise = null;
    this._pending = [];
    this._onListeners = new Map();
    this._config = {
      wasmUrl: DEFAULT_WASM_URL,
      width: undefined,
      height: undefined,
      fps: undefined,
      durationInFrames: undefined,
      loop: true,
      muted: false,
      volume: 1,
      playbackRate: 1,
      autoSize: true,
      autoPlay: false,
      compositionId: undefined,
      scene: undefined,
      component: undefined,
      inputProps: undefined,
      defaultProps: undefined,
    };
    this._initialFrame = 0;
    this._disposed = false;
  }

  get canvas() {
    return this._canvas;
  }

  get engine() {
    return this._engine;
  }

  get playerRef() {
    return this;
  }

  get backendUsed() {
    return this._engine ? this._engine.getBackend() : 'none';
  }

  get ready() {
    return !!this._engine;
  }

  whenReady() {
    return this._initPromise ?? Promise.resolve(this);
  }

  connectedCallback() {
    this._disposed = false;
    if (!this._initPromise) this._ensureEngine();
  }

  disconnectedCallback() {
    // React StrictMode / DOM moves disconnect then reconnect in the same tick.
    Promise.resolve().then(() => {
      if (!this.isConnected && this._engine) {
        this._disposed = true;
        try {
          this._engine.dispose();
        } catch {}
      }
    });
  }

  _ensureEngine() {
    if (this._initPromise) return this._initPromise;
    const cfg = this._config;
    // Apply composition-related config before init so the first frame is right.
    const engineOpts = {
      canvas: this._canvas,
      eventTarget: this,
      host: this,
      wasmUrl: cfg.wasmUrl,
      forceBackend: cfg.forceBackend,
      width: this._numAttr('width') ?? cfg.width,
      height: this._numAttr('height') ?? cfg.height,
      fps: this._numAttr('fps') ?? cfg.fps,
      durationInFrames:
        this._numAttr('duration-in-frames') ?? this._numAttr('duration') ?? cfg.durationInFrames,
      loop: cfg.loop,
      muted: cfg.muted,
      volume: cfg.volume,
      playbackRate: cfg.playbackRate,
      scene: cfg.scene,
      component: cfg.component,
      inputProps: cfg.inputProps,
      defaultProps: cfg.defaultProps,
      compositionId: cfg.compositionId,
      autoSize: cfg.autoSize,
      frame: this._initialFrame,
    };
    this._initPromise = createPlayerCore(engineOpts)
      .then((engine) => {
        if (this._disposed) {
          engine.dispose();
          return this;
        }
        this._engine = engine;
        // Re-apply any property mutations that arrived while loading.
        engine.setCompositionOptions({
          scene: this._config.scene,
          component: this._config.component,
          inputProps: this._config.inputProps,
          defaultProps: this._config.defaultProps,
          width: this._numAttr('width') ?? this._config.width,
          height: this._numAttr('height') ?? this._config.height,
          fps: this._numAttr('fps') ?? this._config.fps,
          durationInFrames:
            this._numAttr('duration-in-frames') ??
            this._numAttr('duration') ??
            this._config.durationInFrames,
          compositionId: this._config.compositionId,
        });
        const pending = this._pending.splice(0);
        for (const fn of pending) {
          try {
            fn(engine);
          } catch (e) {
            console.error(e);
          }
        }
        if (this._initialFrame) engine.seekTo(this._initialFrame);
        this.dispatchEvent(new CustomEvent('ready', { detail: { engine }, bubbles: true, composed: true }));
        if (this._onListeners.has('ready')) {
          for (const cb of this._onListeners.get('ready')) cb({ engine });
        }
        if (this._config.autoPlay || boolAttr(this.getAttribute('autoplay'))) {
          engine.play();
        }
        return this;
      })
      .catch((err) => {
        console.error('<rattle-player> init failed:', err);
        this.dispatchEvent(new CustomEvent('error', { detail: { error: String(err) }, bubbles: true, composed: true }));
        this._initError = err;
        return this;
      });
    return this._initPromise;
  }

  _numAttr(name) {
    const v = this.getAttribute(name);
    if (v === null || v === '') return undefined;
    const n = Number(v);
    return Number.isFinite(n) ? n : undefined;
  }

  attributeChangedCallback(name, oldValue, newValue) {
    if (oldValue === newValue) return;
    switch (name) {
      case 'wasm-url':
        this._config.wasmUrl = newValue ?? DEFAULT_WASM_URL;
        break;
      case 'width':
      case 'height':
      case 'fps':
        this.configure({ [name]: this._numAttr(name) });
        break;
      case 'duration':
      case 'duration-in-frames':
        this.configure({ durationInFrames: this._numAttr(name) });
        break;
      case 'frame':
        this.frame = this._numAttr('frame') ?? 0;
        break;
      case 'autoplay':
        this.autoPlay = boolAttr(newValue);
        break;
      case 'loop':
        this.loop = boolAttr(newValue);
        break;
      case 'muted':
        this.muted = boolAttr(newValue);
        break;
      case 'playback-rate':
        this.playbackRate = Number(newValue) || 1;
        break;
      case 'volume':
        this.volume = Number(newValue);
        break;
      case 'controls':
        this.controls = boolAttr(newValue);
        break;
      case 'auto-size':
        this.autoSize = boolAttr(newValue);
        break;
      case 'composition-id':
        this._config.compositionId = newValue ?? undefined;
        break;
      default:
        break;
    }
  }

  configure(patch = {}) {
    Object.assign(this._config, patch);
    if (this._engine) {
      const compPatch = {};
      for (const k of [
        'width',
        'height',
        'fps',
        'durationInFrames',
        'scene',
        'component',
        'inputProps',
        'defaultProps',
        'compositionId',
        'forceBackend',
      ]) {
        if (k in patch) compPatch[k] = patch[k];
      }
      if (Object.keys(compPatch).length) {
        this._engine.setCompositionOptions(compPatch);
      }
      if ('volume' in patch && patch.volume !== undefined) this._engine.setVolume(patch.volume);
      if ('muted' in patch && patch.muted !== undefined) this._engine.setMuted(patch.muted);
      if ('loop' in patch && patch.loop !== undefined) this._engine.setLoop(patch.loop);
      if ('playbackRate' in patch && patch.playbackRate !== undefined && patch.playbackRate !== this._engine.getPlaybackRate()) {
        this._engine.setPlaybackRate(patch.playbackRate);
      }
    }
  }

  // ---- Reflected JS properties ----
  get scene() { return this._config.scene; }
  set scene(v) { this.configure({ scene: v }); }

  get component() { return this._config.component; }
  set component(v) { this.configure({ component: v }); }

  get composition() { return this._config.component ?? this._config.scene; }
  set composition(v) {
    if (typeof v === 'function') this.configure({ component: v });
    else if (v && Array.isArray(v.ops)) this.configure({ scene: v });
    else if (v && typeof v === 'object') {
      const patch = {};
      if (v.scene) patch.scene = v.scene;
      if (v.component) patch.component = v.component;
      for (const k of ['width', 'height', 'fps', 'durationInFrames', 'id']) {
        if (v[k] !== undefined) patch[k === 'id' ? 'compositionId' : k] = v[k];
      }
      this.configure(patch);
    }
  }

  get inputProps() { return this._engine ? this._engine.getInputProps() : this._config.inputProps ?? {}; }
  set inputProps(v) {
    this._config.inputProps = v;
    if (this._engine) this._engine.setInputProps(v);
  }

  get defaultProps() { return this._config.defaultProps; }
  set defaultProps(v) { this._config.defaultProps = v; if (this._engine) this._engine.setCompositionOptions({ defaultProps: v }); }

  get wasmUrl() { return this._config.wasmUrl; }
  set wasmUrl(v) { this._config.wasmUrl = v; if (this._engine) this._engine.setCompositionOptions({ wasmUrl: v }); }

  get width() { return this._engine ? this._engine.getVideoConfig().width : this._config.width ?? 1920; }
  set width(v) { this.configure({ width: Number(v) }); }
  get height() { return this._engine ? this._engine.getVideoConfig().height : this._config.height ?? 1080; }
  set height(v) { this.configure({ height: Number(v) }); }
  get fps() { return this._engine ? this._engine.getVideoConfig().fps : this._config.fps ?? 30; }
  set fps(v) { this.configure({ fps: Number(v) }); }
  get durationInFrames() {
    return this._engine ? this._engine.getVideoConfig().durationInFrames : this._config.durationInFrames ?? 150;
  }
  set durationInFrames(v) { this.configure({ durationInFrames: Number(v) }); }
  get compositionId() { return this._config.compositionId; }
  set compositionId(v) { this.configure({ compositionId: v }); }

  get loop() { return this._config.loop; }
  set loop(v) {
    this._config.loop = !!v;
    if (this._engine) this._engine.setLoop(!!v);
    this.toggleAttribute('loop', !!v);
  }
  get muted() { return this._config.muted; }
  set muted(v) {
    this._config.muted = !!v;
    if (this._engine) this._engine.setMuted(!!v);
    this.toggleAttribute('muted', !!v);
  }
  get volume() { return this._config.volume; }
  set volume(v) {
    const n = Number(v);
    this._config.volume = n;
    if (this._engine) this._engine.setVolume(n);
  }
  get playbackRate() { return this._config.playbackRate; }
  set playbackRate(v) {
    const n = Number(v);
    this._config.playbackRate = n;
    if (this._engine) this._engine.setPlaybackRate(n);
  }
  get autoPlay() { return this._config.autoPlay; }
  set autoPlay(v) {
    this._config.autoPlay = !!v;
    if (this._engine && v && !this._engine.isPlaying()) this._engine.play();
  }
  get controls() { return this._config.controls; }
  set controls(v) { this._config.controls = !!v; }
  get autoSize() { return this._config.autoSize; }
  set autoSize(v) {
    this._config.autoSize = !!v;
    if (this._engine) this._engine.setAutoSize(!!v);
  }
  get frame() { return this._engine ? this._engine.getCurrentFrame() : this._initialFrame; }
  set frame(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return;
    this._initialFrame = n;
    if (this._engine) this._engine.seekTo(n);
    else {
      this._pending.push((engine) => engine.seekTo(n));
    }
  }

  // ---- PlayerRef imperative API (proxied + queued until ready) ----
  _call(method, args) {
    if (this._engine && this._engine._initialized) {
      return this._engine[method](...args);
    }
    if (method === 'getCurrentFrame') return this._initialFrame ?? 0;
    if (method === 'isPlaying') return false;
    if (method === 'getVideoConfig') {
      return {
        width: this._config.width,
        height: this._config.height,
        fps: this._config.fps,
        durationInFrames: this._config.durationInFrames,
        id: this._config.compositionId,
      };
    }
    if (method === 'getVolume') return this._config.volume;
    if (method === 'getPlaybackRate') return this._config.playbackRate;
    this._pending.push((engine) => engine[method](...args));
    return undefined;
  }

  play() { return this._call('play', []); }
  pause() { return this._call('pause', []); }
  toggle() { return this._call('toggle', []); }
  seekTo(frame) { return this._call('seekTo', [frame]); }
  setVolume(v) {
    this._config.volume = Number(v);
    return this._call('setVolume', [v]);
  }
  getVolume() { return this._engine ? this._engine.getVolume() : this._config.volume; }
  setPlaybackRate(r) {
    this._config.playbackRate = Number(r);
    return this._call('setPlaybackRate', [r]);
  }
  getPlaybackRate() { return this._engine ? this._engine.getPlaybackRate() : this._config.playbackRate; }
  requestFullscreen() {
    if (this._engine) return this._engine.requestFullscreen();
    if (typeof HTMLElement !== 'undefined' && typeof HTMLElement.prototype.requestFullscreen === 'function') {
      return HTMLElement.prototype.requestFullscreen.call(this);
    }
    return Promise.reject(new Error('requestFullscreen unavailable'));
  }
  exitFullscreen() {
    if (this._engine) return this._engine.exitFullscreen();
    if (typeof document !== 'undefined' && document.exitFullscreen) return document.exitFullscreen();
    return Promise.resolve();
  }
  getCurrentFrame() { return this._engine ? this._engine.getCurrentFrame() : this._initialFrame ?? 0; }
  isPlaying() { return this._engine ? this._engine.isPlaying() : false; }
  getVideoConfig() {
    return this._engine
      ? this._engine.getVideoConfig()
      : {
          width: this._config.width,
          height: this._config.height,
          fps: this._config.fps,
          durationInFrames: this._config.durationInFrames,
          id: this._config.compositionId,
        };
  }
  setInputProps(props) {
    this.inputProps = props;
  }
  renderFrameNow(frame, opts) {
    if (this._engine) return this._engine.renderFrameNow(frame, opts);
    return null;
  }
  uploadTexture(id, width, height, rgba) {
    if (this._engine) return this._engine.uploadTexture(id, width, height, rgba);
    this._pending.push((engine) => engine.uploadTexture(id, width, height, rgba));
    return true;
  }
  loadTexture(id, url) {
    if (this._engine) return this._engine.loadTexture(id, url);
    return this._call('loadTexture', [id, url]);
  }
  readPixels() { return this._engine ? this._engine.readPixels() : null; }
  getPixel(x, y) { return this._engine ? this._engine.getPixel(x, y) : null; }
  getFrameHash() { return this._engine ? this._engine.getFrameHash() : 0; }
  getCanvasHash() { return this._engine ? this._engine.getCanvasHash() : Promise.resolve(0); }
  canvasIsNonBlank() { return this._engine ? this._engine.canvasIsNonBlank() : Promise.resolve(false); }
  getBackend() { return this._engine ? this._engine.getBackend() : 'none'; }
  getBackendInfo() { return this._engine ? this._engine.getBackendInfo() : { backend: 'none' }; }
  getAudioInfo() { return this._engine ? this._engine.getAudioInfo() : { contextState: 'none', workletLoaded: false }; }
  getLastResize() { return this._engine ? this._engine.getLastResize() : null; }

  /** Subscribe to player events; callback receives event.detail. Returns unsubscribe. */
  on(type, cb) {
    if (!this._onListeners.has(type)) this._onListeners.set(type, new Set());
    this._onListeners.get(type).add(cb);
    if (!this._bridgedTypes) this._bridgedTypes = new Set();
    if (!this._bridgedTypes.has(type)) {
      this._bridgedTypes.add(type);
      this.addEventListener(type, (ev) => {
        const set = this._onListeners.get(type);
        if (set) {
          for (const fn of [...set]) {
            try {
              fn(ev.detail);
            } catch (e) {
              console.error(e);
            }
          }
        }
      });
    }
    return () => this._onListeners.get(type)?.delete(cb);
  }

  dispose() {
    this._disposed = true;
    if (this._engine) this._engine.dispose();
  }
}

export function registerRattlePlayer(tagName = 'rattle-player') {
  if (typeof customElements !== 'undefined' && !customElements.get(tagName)) {
    customElements.define(tagName, RattlePlayerElement);
  }
  return tagName;
}

registerRattlePlayer();
