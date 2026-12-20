// @remotion-rattle/player -- engine-agnostic player controller.
//
// Loads build/engine.wasm (zero-import WASM32 module), evaluates compositions
// (Remotion-style hook components or declarative scene descriptors) into the
// Scene IR binary packet, rasterizes 1080p frames inside WASM, and presents
// them through WebGPU (WGSL textured quad) or Canvas2D (putImageData).
// Playback runs on requestAnimationFrame; audio uses a real AudioWorkletNode
// routed through a GainNode (volume) when available.

import {
  withFrameContext,
  evaluateSceneDescriptor,
  parseColor,
  EASE_IDS,
  BLEND_IDS,
  easeProgressFrames,
} from './timeline.mjs';

const MAX_DUR_Q16 = 0x7fffffff;
const INF_FRAMES = 32767;

function q16(v) {
  return Math.round(v * 65536);
}

function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

class Emitter {
  constructor() {
    this._listeners = new Map();
  }
  addEventListener(type, cb) {
    if (!this._listeners.has(type)) this._listeners.set(type, new Set());
    this._listeners.get(type).add(cb);
    return () => this.removeEventListener(type, cb);
  }
  removeEventListener(type, cb) {
    this._listeners.get(type)?.delete(cb);
  }
  on(type, cb) {
    if (!this._detailListeners) this._detailListeners = new Map();
    if (!this._detailListeners.has(type)) this._detailListeners.set(type, new Set());
    this._detailListeners.get(type).add(cb);
    return () => this._detailListeners.get(type)?.delete(cb);
  }
  _emit(type, detail = {}) {
    const evt = { type, detail, target: this, currentTarget: this };
    const set = this._listeners.get(type);
    if (set) {
      for (const cb of [...set]) {
        try {
          cb(evt);
        } catch (e) {
          // listener errors must not break playback
          console.error(e);
        }
      }
    }
    const dset = this._detailListeners?.get(type);
    if (dset) {
      for (const cb of [...dset]) {
        try {
          cb(detail);
        } catch (e) {
          console.error(e);
        }
      }
    }
    if (this._eventTarget && typeof this._eventTarget.dispatchEvent === 'function') {
      try {
        const CustomEventCtor = this._eventTarget.ownerDocument?.defaultView?.CustomEvent ?? globalThis.CustomEvent;
        this._eventTarget.dispatchEvent(
          new CustomEventCtor(type, { detail, bubbles: true, composed: true })
        );
      } catch {
        // ignore event dispatch failures in exotic environments
      }
    }
  }
}

const AUDIO_WORKLET_CODE = `
class RattleTimelineProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.playing = false;
    this.phase = 0;
    this.port.onmessage = (e) => {
      const d = e.data;
      if (d && d.type === 'state') {
        this.playing = !!d.playing;
      }
    };
  }
  process(inputs, outputs) {
    const out = outputs[0];
    for (let ch = 0; ch < out.length; ch++) {
      const o = out[ch];
      if (!this.playing) {
        o.fill(0);
        continue;
      }
      for (let i = 0; i < o.length; i++) {
        this.phase += 440 / sampleRate;
        if (this.phase > 1) this.phase -= 1;
        o[i] = Math.sin(this.phase * 2 * Math.PI) * 0.03;
      }
    }
    return true;
  }
}
try { registerProcessor('rattle-timeline-processor', RattleTimelineProcessor); } catch (e) {}
`;

const WEBGPU_WGSL = `
struct VSOut {
  @builtin(position) pos: vec4f,
  @location(0) uv: vec2f,
};
@vertex
fn vs(@builtin(vertex_index) vi: u32) -> VSOut {
  var p = array<vec2f, 3>(vec2f(-1.0, -1.0), vec2f(3.0, -1.0), vec2f(-1.0, 3.0));
  var o: VSOut;
  let xy = p[vi];
  o.pos = vec4f(xy, 0.0, 1.0);
  o.uv = vec2f((xy.x + 1.0) * 0.5, (1.0 - xy.y) * 0.5);
  return o;
}
@group(0) @binding(0) var samp: sampler;
@group(0) @binding(1) var tex: texture_2d<f32>;
@fragment
fn fs(in: VSOut) -> @location(0) vec4f {
  let c = textureSample(tex, samp, in.uv);
  return vec4f(c.rgb * c.a, c.a);
}
`;

export class RattlePlayerCore {
  constructor(options = {}) {
    this._opts = {
      wasmUrl: './engine.wasm',
      forceBackend: undefined,
      eventTarget: undefined,
      host: undefined,
      ...options,
    };
    this._emitter = new Emitter();
    this._emitter._eventTarget = options.eventTarget;
    this._canvas = options.canvas;
    this._wasm = null;
    this._memory = null;
    this._backend = 'none';
    this._webgpu = null;
    this._ctx2d = null;
    this._composition = null;
    this._props = { ...(options.defaultProps ?? {}), ...(options.inputProps ?? {}) };
    this._frame = 0;
    this._playhead = 0;
    this._playing = false;
    this._rafId = 0;
    this._anchorFrame = 0;
    this._anchorWall = 0;
    this._volume = options.volume ?? 1;
    this._muted = options.muted ?? false;
    this._playbackRate = options.playbackRate ?? 1;
    this._loop = options.loop ?? true;
    this._audio = null;
    this._audioReadyPromise = null;
    this._disposed = false;
    this._textureReady = new Set();
    this._fbViewCache = null;
    this._sceneScratch = null;
    this._initialFrame = options.frame ?? 0;
    this._autoSize = options.autoSize ?? true;
    this._resizeObserver = null;
    this._lastRenderedOps = 0;
    this._lastResize = null;
    this._initialized = false;
  }

  // ---- Emitter pass-through ----
  addEventListener(type, cb) {
    return this._emitter.addEventListener(type, cb);
  }
  removeEventListener(type, cb) {
    return this._emitter.removeEventListener(type, cb);
  }
  on(type, cb) {
    return this._emitter.on(type, cb);
  }
  _emit(type, detail) {
    this._emitter._emit(type, detail);
  }

  async _init() {
    const wasmUrl = this._opts.wasmUrl;
    let instance;
    try {
      const res = await fetch(wasmUrl);
      if (!res.ok) throw new Error(`fetch ${wasmUrl} -> ${res.status}`);
      let mod;
      const ct = res.headers.get('content-type') || '';
      // instantiateStreaming only works with application/wasm and http(s)
      if (typeof WebAssembly.instantiateStreaming === 'function' && ct.includes('application/wasm')) {
        try {
          const cloned = res.clone();
          mod = (await WebAssembly.instantiateStreaming(cloned, {})).module;
        } catch {
          mod = null;
        }
      }
      if (!mod) {
        const bytes = await res.arrayBuffer();
        mod = await WebAssembly.compile(bytes);
      }
      const imports = WebAssembly.Module.imports(mod);
      if (imports.length !== 0) {
        throw new Error('engine.wasm unexpectedly imports: ' + JSON.stringify(imports));
      }
      instance = await WebAssembly.instantiate(mod, {});
    } catch (e) {
      if (this._opts.fallbackWasmBytes) {
        instance = await WebAssembly.instantiate(this._opts.fallbackWasmBytes, {});
      } else {
        throw e;
      }
    }
    this._wasm = instance.exports;
    this._memory = this._wasm.memory;
    if (!this._memory) throw new Error('engine.wasm did not export memory');
    const arenaPtr = this._wasm.arena_ptr();
    const arenaSize = this._wasm.arena_size();
    if (arenaPtr + arenaSize > this._memory.buffer.byteLength) {
      throw new Error('engine.wasm arena outside linear memory');
    }
    this._scenePtr = this._wasm.scene_ptr();
    this._sceneMax = this._wasm.scene_max_bytes();
    this._fbPtr = this._wasm.fb_ptr();
    this._fbMax = this._wasm.fb_max_bytes();
    if (this._opts.onWasmReady) this._opts.onWasmReady(this._wasm, this._memory);

    await this._initBackend();
    this._applyCompositionOptions();
    this._setupResizeObserver();
    this._initialized = true;
    if (this._initialFrame) {
      this._frame = clamp(Math.round(this._initialFrame), 0, Math.max(0, (this._composition?.durationInFrames ?? 1) - 1));
      this._playhead = this._frame;
    }
    if (this._composition?.component || this._composition?.scene) {
      this._renderFrameAt(this._frame << 16, true);
    }
    return this;
  }

  /**
   * Capability probe: some headless / SwiftShader Chrome builds expose a
   * WebGPU adapter and execute render passes, but never composite a WebGPU
   * canvas onto the page (snapshot is blank white). Render a 16x16 red clear
   * into a throwaway canvas and snapshot it via createImageBitmap; only use
   * the WebGPU presentation backend when this produces actual pixels.
   */
  async _webgpuCanvasProbe(device) {
    if (
      typeof document === 'undefined' ||
      typeof createImageBitmap !== 'function' ||
      typeof OffscreenCanvas === 'undefined' ||
      typeof requestAnimationFrame !== 'function'
    ) {
      return true;
    }
    try {
      const probe = document.createElement('canvas');
      probe.width = 16;
      probe.height = 16;
      const pctx = probe.getContext('webgpu');
      if (!pctx) return false;
      const format = navigator.gpu.getPreferredCanvasFormat();
      pctx.configure({ device, format, alphaMode: 'opaque' });
      const enc = device.createCommandEncoder();
      const pass = enc.beginRenderPass({
        colorAttachments: [
          {
            view: pctx.getCurrentTexture().createView(),
            clearValue: { r: 1, g: 0, b: 0, a: 1 },
            loadOp: 'clear',
            storeOp: 'store',
          },
        ],
      });
      pass.end();
      device.queue.submit([enc.finish()]);
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      const bmp = await createImageBitmap(probe);
      const oc = new OffscreenCanvas(16, 16);
      const c2 = oc.getContext('2d');
      c2.drawImage(bmp, 0, 0);
      bmp.close?.();
      const d = c2.getImageData(8, 8, 1, 1).data;
      return d[0] > 200 && d[1] < 50 && d[3] > 200;
    } catch {
      return false;
    }
  }

  async _initBackend() {
    const force = this._opts.forceBackend;
    let webgpuTried = false;
    this._webgpuDiag = { adapterAvailable: false, adapterInfo: null, probePassed: null, fallbackReason: null };
    if (force !== 'canvas2d' && typeof navigator !== 'undefined' && navigator.gpu) {
      webgpuTried = true;
      this._webgpuTried = true;
      try {
        const adapter = await navigator.gpu.requestAdapter({ powerPreference: 'low-power' });
        if (adapter) {
          this._webgpuDiag.adapterAvailable = true;
          const adapterInfo = adapter.info
            ? {
                vendor: adapter.info.vendor,
                architecture: adapter.info.architecture,
                device: adapter.info.device,
                description: adapter.info.description,
              }
            : null;
          this._webgpuDiag.adapterInfo = adapterInfo;
          const device = await adapter.requestDevice();
          const probeOk = await this._webgpuCanvasProbe(device);
          this._webgpuDiag.probePassed = probeOk;
          if (!probeOk) {
            this._webgpuDiag.fallbackReason = 'webgpu-canvas-presentation-probe-blank';
            this._webgpuError = 'WebGPU canvas presentation probe returned a blank snapshot (headless/SwiftShader)';
            throw new Error(this._webgpuError);
          }
          const canvas = this._canvas;
          const gctx = canvas.getContext('webgpu');
          if (!gctx) throw new Error('canvas.getContext("webgpu") returned null');
          const format = navigator.gpu.getPreferredCanvasFormat();
          gctx.configure({ device, format, alphaMode: 'premultiplied' });
          const module = device.createShaderModule({ code: WEBGPU_WGSL });
          const pipeline = device.createRenderPipeline({
            layout: 'auto',
            vertex: { module, entryPoint: 'vs' },
            fragment: { module, entryPoint: 'fs', targets: [{ format }] },
            primitive: { topology: 'triangle-list' },
          });
          const sampler = device.createSampler({ magFilter: 'linear', minFilter: 'linear' });
          this._webgpu = {
            adapter,
            device,
            gctx,
            format,
            module,
            pipeline,
            sampler,
            texture: null,
            view: null,
            bindGroup: null,
            width: 0,
            height: 0,
            adapterInfo,
          };
          this._backend = 'webgpu';
          device.lost?.then?.(() => {
            if (this._backend === 'webgpu') {
              this._backend = 'canvas2d-lost';
            }
          });
          return;
        } else {
          this._webgpuDiag.fallbackReason = 'no-webgpu-adapter';
        }
      } catch (e) {
        this._webgpuError = String(e);
        this._webgpu = null;
        if (!this._webgpuDiag.fallbackReason) this._webgpuDiag.fallbackReason = 'webgpu-init-error';
      }
    } else if (force === 'canvas2d') {
      this._webgpuDiag.fallbackReason = 'forced-canvas2d';
      this._webgpuTried = false;
    } else {
      this._webgpuDiag.fallbackReason = 'navigator.gpu-unavailable';
    }
    // Canvas2D fallback
    try {
      this._ctx2d = this._canvas.getContext('2d', { alpha: true });
      this._backend = 'canvas2d';
    } catch (e) {
      this._backend = 'none';
      this._backendError = String(e);
    }
    if (!webgpuTried) this._webgpuTried = false;
  }

  _webgpuEnsureTarget(w, h) {
    const g = this._webgpu;
    if (!g) return;
    if (g.texture && g.width === w && g.height === h) return;
    if (g.texture) g.texture.destroy();
    const texture = g.device.createTexture({
      size: [w, h],
      format: 'rgba8unorm',
      usage: GPUTextureUsage.TEXTURE_BINDING | GPUTextureUsage.COPY_DST,
    });
    const view = texture.createView();
    const bindGroup = g.device.createBindGroup({
      layout: g.pipeline.getBindGroupLayout(0),
      entries: [
        { binding: 0, resource: g.sampler },
        { binding: 1, resource: view },
      ],
    });
    g.texture = texture;
    g.view = view;
    g.bindGroup = bindGroup;
    g.width = w;
    g.height = h;
  }

  _setupResizeObserver() {
    if (typeof ResizeObserver === 'undefined' || typeof this._canvas === 'undefined') return;
    try {
      this._resizeObserver = new ResizeObserver((entries) => {
        for (const entry of entries) {
          const r = entry.contentRect;
          this._lastResize = { width: Math.round(r.width), height: Math.round(r.height) };
          try {
            this._canvas.dataset.renderedWidth = String(Math.round(r.width));
            this._canvas.dataset.renderedHeight = String(Math.round(r.height));
          } catch {}
          this._emit('resize', { ...this._lastResize });
        }
      });
      this._resizeObserver.observe(this._opts.host ?? this._canvas);
    } catch {
      this._resizeObserver = null;
    }
  }

  // ---- Options / composition ----
  setCompositionOptions(patch) {
    Object.assign(this._opts, patch);
    if (!this._initialized) return;
    this._applyCompositionOptions();
    this._renderCurrent();
  }

  _applyCompositionOptions() {
    const o = this._opts;
    const scene = o.scene;
    const component = o.component;
    let comp;
    if (scene) {
      comp = {
        scene,
        width: o.width ?? scene.width ?? 1920,
        height: o.height ?? scene.height ?? 1080,
        fps: o.fps ?? scene.fps ?? 30,
        durationInFrames: o.durationInFrames ?? scene.durationInFrames ?? 150,
        compositionId: o.compositionId ?? o.id ?? 'scene',
      };
    } else if (component) {
      const meta = (component && component.meta) || {};
      comp = {
        component,
        width: o.width ?? meta.width ?? 1920,
        height: o.height ?? meta.height ?? 1080,
        fps: o.fps ?? meta.fps ?? 30,
        durationInFrames: o.durationInFrames ?? meta.durationInFrames ?? 150,
        compositionId: o.compositionId ?? meta.id ?? 'component',
      };
    } else {
      comp = {
        width: o.width ?? 1920,
        height: o.height ?? 1080,
        fps: o.fps ?? 30,
        durationInFrames: o.durationInFrames ?? 150,
        compositionId: o.compositionId ?? 'empty',
      };
    }
    this._composition = comp;
    if (o.defaultProps || o.inputProps) {
      this._props = { ...(o.defaultProps ?? {}), ...(o.inputProps ?? {}) };
    }
    this._canvas.width = comp.width;
    this._canvas.height = comp.height;
    this._webgpuEnsureTarget(comp.width, comp.height);
    this._fbViewCache = null;
    this._frame = clamp(this._frame, 0, Math.max(0, comp.durationInFrames - 1));
    this._playhead = clamp(this._playhead, 0, Math.max(0, comp.durationInFrames - 1));
  }

  setInputProps(props) {
    this._props = { ...(this._opts.defaultProps ?? {}), ...(props ?? {}) };
    this._opts.inputProps = props;
    if (this._initialized && (this._composition?.component || this._composition?.scene)) {
      this._renderCurrent();
    }
  }

  getInputProps() {
    return this._props;
  }

  // ---- Evaluation + Scene IR encoding ----
  _evaluateOps(frameQ16) {
    const comp = this._composition;
    if (!comp) return [];
    const frame = frameQ16 / 65536;
    if (comp.component) {
      const res = withFrameContext(
        {
          frame,
          fps: comp.fps,
          width: comp.width,
          height: comp.height,
          durationInFrames: comp.durationInFrames,
          compositionId: comp.compositionId,
        },
        () =>
          comp.component(this._props, {
            frame,
            fps: comp.fps,
            width: comp.width,
            height: comp.height,
            durationInFrames: comp.durationInFrames,
            compositionId: comp.compositionId,
          })
      );
      if (res && typeof res.then === 'function') {
        throw new Error('Rattle player component() must be synchronous (returned a Promise)');
      }
      if (Array.isArray(res)) return res.filter(Boolean);
      if (res && Array.isArray(res.ops)) return res.ops.filter(Boolean);
      return [];
    }
    if (comp.scene) {
      return evaluateSceneDescriptor(comp.scene, frame, this._props);
    }
    return [];
  }

  _computeTe(op, atFrame, easeSpec) {
    const from = op.from ?? 0;
    const dur = op.dur ?? Infinity;
    let t = 0;
    if (Number.isFinite(dur)) {
      if (dur > 0) t = (atFrame - from) / dur;
    } else if (atFrame > from) {
      t = (atFrame - from) / INF_FRAMES;
    }
    t = clamp(t, 0, 1);
    if (typeof easeSpec === 'function') return clamp(easeSpec(t), 0, 1);
    const name = typeof easeSpec === 'string' ? easeSpec : 'linear';
    return easeProgressFrames(name, t);
  }

  _bakeAndEncode(view, base, op, kind, frameQ16, te) {
    // Static emit path: active exactly at frameQ16 (from=frameQ16, dur=1).
    const staticFrom = frameQ16;
    const staticDur = 1;
    const word = (i, v) => {
      view[base + i] = v | 0;
    };
    word(0, kind);
    word(1, staticFrom);
    word(2, staticDur);
    word(3, 0);
    const lerp = (v) => {
      if (Array.isArray(v)) return v[0] + ((v[1] ?? v[0]) - v[0]) * te;
      if (typeof v === 'number') return v;
      return 0;
    };
    if (kind === 3) {
      const x = lerp(op.x ?? [op.x0 ?? 0, op.x1 ?? op.x0 ?? 0]);
      let y;
      if (op.y !== undefined) y = lerp(op.y);
      else y = lerp([op.y0 ?? 0, op.y1 ?? op.y0 ?? 0]);
      const w = Math.round(lerp(op.w ?? 0));
      const h = Math.round(lerp(op.h ?? 0));
      const c = op.color !== undefined ? parseColor(op.color, this._props) : [op.r ?? 0, op.g ?? 0, op.b ?? 0, op.a ?? 255];
      word(4, q16(x)); word(5, q16(y)); word(6, q16(x)); word(7, q16(y));
      word(8, w); word(9, h);
      word(10, c[0]); word(11, c[1]); word(12, c[2]); word(13, c[3]);
      word(14, BLEND_IDS[op.blend ?? 'normal'] ?? 0);
      word(15, 0);
      return true;
    }
    if (kind === 4) {
      const cx = lerp(op.cx ?? op.x ?? [op.cx0 ?? 0, op.cx1 ?? op.cx0 ?? 0]);
      const cy = lerp(op.cy ?? op.y ?? [op.cy0 ?? 0, op.cy1 ?? op.cy0 ?? 0]);
      const rr = lerp(op.r ?? [op.r0 ?? 0, op.r1 ?? op.r0 ?? 0]);
      const c = op.color !== undefined ? parseColor(op.color, this._props) : [op.rr ?? 0, op.gg ?? 0, op.bb ?? 0, op.alpha ?? 255];
      word(4, q16(cx)); word(5, q16(cy)); word(6, q16(cx)); word(7, q16(cy));
      word(8, q16(rr)); word(9, q16(rr));
      word(10, c[0]); word(11, c[1]); word(12, c[2]); word(13, c[3]);
      word(14, BLEND_IDS[op.blend ?? 'normal'] ?? 0);
      word(15, 0);
      return true;
    }
    if (kind === 5) {
      const cx = lerp(op.cx ?? 0);
      const cy = lerp(op.cy ?? 0);
      const outerR = lerp(op.outerR ?? op.radius ?? op.r ?? 0);
      const innerR = lerp(op.innerR ?? outerR * 0.45);
      const rot = lerp(op.rot ?? 0);
      const c = op.color !== undefined ? parseColor(op.color, this._props) : [op.rr ?? 0, op.gg ?? 0, op.bb ?? 0, op.alpha ?? 255];
      word(4, q16(cx)); word(5, q16(cy)); word(6, q16(outerR)); word(7, q16(innerR));
      word(8, Math.round(op.points ?? 5)); word(9, q16(rot));
      word(10, c[0]); word(11, c[1]); word(12, c[2]); word(13, c[3]);
      word(14, BLEND_IDS[op.blend ?? 'normal'] ?? 0);
      word(15, 0);
      return true;
    }
    if (kind === 6) {
      const x0 = lerp(op.x0 ?? 0), y0 = lerp(op.y0 ?? 0);
      const x1 = lerp(op.x1 ?? 0), y1 = lerp(op.y1 ?? 0);
      const c = op.color !== undefined ? parseColor(op.color, this._props) : [op.rr ?? 255, op.gg ?? 255, op.bb ?? 255, op.alpha ?? 255];
      word(4, q16(x0)); word(5, q16(y0)); word(6, q16(x1)); word(7, q16(y1));
      word(8, q16(lerp(op.width ?? 2)));
      word(9, c[0]); word(10, c[1]); word(11, c[2]); word(12, c[3]);
      word(13, BLEND_IDS[op.blend ?? 'normal'] ?? 0);
      word(14, 0); word(15, 0);
      return true;
    }
    if (kind === 7) {
      const x = lerp(op.x ?? 0), y = lerp(op.y ?? 0);
      const w = lerp(op.w ?? op.width ?? 0), h = lerp(op.h ?? op.height ?? 0);
      const tint = op.tint ? parseColor(op.tint, this._props) : [255, 255, 255, 255];
      const flags = (op.nearest ? 1 : 0) | (op.tint ? 2 : 0);
      word(4, Math.round(op.texId ?? op.tex ?? op.texture ?? 0));
      word(5, q16(x)); word(6, q16(y)); word(7, q16(w)); word(8, q16(h));
      word(9, Math.round(op.alpha ?? 255));
      word(10, BLEND_IDS[op.blend ?? 'normal'] ?? 0);
      word(11, flags);
      word(12, tint[0]); word(13, tint[1]); word(14, tint[2]);
      word(15, 0);
      return true;
    }
    return false;
  }

  _encodeOp(view, base, op, frameQ16) {
    if (!op) return false;
    const visFrom = op._visFrom;
    const visDur = op._visDur;
    if (visFrom !== undefined) {
      const f = frameQ16 / 65536;
      if (!(f >= visFrom && f < visFrom + visDur)) return false;
    }
    const kindNames = {
      bg: 1, bg_solid: 1, solid: 1,
      bg_gradient: 2, gradient: 2,
      rect: 3,
      circle: 4,
      star: 5,
      line: 6,
      image: 7, img: 7,
    };
    const kind = typeof op.kind === 'number' ? op.kind : kindNames[op.kind];
    if (!kind) return false;
    const frame = frameQ16 / 65536;

    // Static-bake kinds: star/line/image, or ops with _bakeFrame, function
    // easing, or non-C-interpolable array sizes.
    const bakeFrame = op._bakeFrame;
    const easeSpec = op.ease ?? 'linear';
    const needBake =
      kind === 5 ||
      kind === 6 ||
      kind === 7 ||
      bakeFrame !== undefined ||
      typeof easeSpec === 'function' ||
      (kind === 3 && (Array.isArray(op.w) || Array.isArray(op.h))) ||
      (op.kind === 'bg_gradient' && Array.isArray(op.dir));
    if (needBake) {
      const atFrame = bakeFrame !== undefined ? bakeFrame : frame;
      // freeze/bake ops use a fixed sampled te independent of the live frame
      const opFrom = op.from ?? 0;
      const opDur = op.dur ?? Infinity;
      let te;
      if (bakeFrame !== undefined || kind === 5 || kind === 6 || kind === 7) {
        // compute te at `atFrame`; static ops with no animation still yield
        // their values because lerp() returns the number itself.
        let tt = 0;
        if (Number.isFinite(opDur)) {
          if (opDur > 0) tt = (atFrame - opFrom) / opDur;
        } else if (atFrame > opFrom) {
          tt = (atFrame - opFrom) / INF_FRAMES;
        }
        tt = clamp(tt, 0, 1);
        te =
          typeof easeSpec === 'function'
            ? clamp(easeSpec(tt), 0, 1)
            : easeProgressFrames(typeof easeSpec === 'string' ? easeSpec : 'linear', tt);
      } else {
        te = this._computeTe(op, frame, easeSpec);
      }
      return this._bakeAndEncode(view, base, op, kind, frameQ16, te);
    }

    const from = op.from ?? 0;
    const dur = op.dur ?? Infinity;
    const fromQ = q16(from);
    let durQ;
    if (dur === Infinity) durQ = MAX_DUR_Q16;
    else {
      durQ = Math.round(dur * 65536);
      if (durQ <= 0) return false;
    }
    if (!(frameQ16 >= fromQ && frameQ16 < fromQ + durQ)) return false;
    const easeId = typeof easeSpec === 'number' ? easeSpec : EASE_IDS[easeSpec] ?? 0;
    const word = (i, v) => {
      view[base + i] = v | 0;
    };
    word(0, kind);
    word(1, fromQ);
    word(2, durQ);
    word(3, easeId);

    if (kind === 1) {
      const c = op.color !== undefined ? parseColor(op.color, this._props) : [op.r ?? 0, op.g ?? 0, op.b ?? 0, op.a ?? 255];
      word(4, c[0]); word(5, c[1]); word(6, c[2]); word(7, c[3]);
      return true;
    }
    if (kind === 2) {
      let r0 = op.r0, g0 = op.g0, b0 = op.b0, r1 = op.r1, g1 = op.g1, b1 = op.b1;
      if (op.fromColor !== undefined) {
        const c = parseColor(op.fromColor, this._props);
        r0 = c[0]; g0 = c[1]; b0 = c[2];
      }
      if (op.toColor !== undefined) {
        const c = parseColor(op.toColor, this._props);
        r1 = c[0]; g1 = c[1]; b1 = c[2];
      }
      word(4, r0 ?? 0); word(5, g0 ?? 0); word(6, b0 ?? 0);
      word(7, r1 ?? 0); word(8, g1 ?? 0); word(9, b1 ?? 0);
      word(10, op.dir === 'horizontal' ? 1 : op.dir === 'diagonal' ? 2 : typeof op.dir === 'number' ? op.dir : 0);
      word(11, op.a ?? 255);
      return true;
    }
    if (kind === 3) {
      let x0, x1;
      if (Array.isArray(op.x)) { x0 = op.x[0]; x1 = op.x[1] ?? op.x[0]; }
      else if (op.x0 !== undefined) { x0 = op.x0; x1 = op.x1 ?? op.x0; }
      else { x0 = op.x ?? 0; x1 = op.x1 ?? x0; }
      let y0, y1;
      if (Array.isArray(op.y)) { y0 = op.y[0]; y1 = op.y[1] ?? op.y[0]; }
      else if (op.y0 !== undefined) { y0 = op.y0; y1 = op.y1 ?? op.y0; }
      else { y0 = op.y ?? 0; y1 = op.y1 ?? y0; }
      const c = op.color !== undefined ? parseColor(op.color, this._props) : [op.r ?? 0, op.g ?? 0, op.b ?? 0, op.a ?? 255];
      word(4, q16(x0)); word(5, q16(y0)); word(6, q16(x1)); word(7, q16(y1));
      word(8, Math.round(op.w ?? 0)); word(9, Math.round(op.h ?? 0));
      word(10, c[0]); word(11, c[1]); word(12, c[2]); word(13, c[3]);
      word(14, BLEND_IDS[op.blend ?? 'normal'] ?? 0);
      word(15, 0);
      return true;
    }
    if (kind === 4) {
      let cx0, cx1;
      if (Array.isArray(op.cx)) { cx0 = op.cx[0]; cx1 = op.cx[1] ?? op.cx[0]; }
      else if (op.cx0 !== undefined) { cx0 = op.cx0; cx1 = op.cx1 ?? op.cx0; }
      else { cx0 = op.cx ?? 0; cx1 = op.cx1 ?? cx0; }
      let cy0, cy1;
      if (Array.isArray(op.cy)) { cy0 = op.cy[0]; cy1 = op.cy[1] ?? op.cy[0]; }
      else if (op.cy0 !== undefined) { cy0 = op.cy0; cy1 = op.cy1 ?? op.cy0; }
      else { cy0 = op.cy ?? 0; cy1 = op.cy1 ?? cy0; }
      let r0, r1;
      if (Array.isArray(op.r)) { r0 = op.r[0]; r1 = op.r[1] ?? op.r[0]; }
      else if (op.r0 !== undefined) { r0 = op.r0; r1 = op.r1 ?? op.r0; }
      else { r0 = op.r ?? 0; r1 = op.r1 ?? r0; }
      const c = op.color !== undefined ? parseColor(op.color, this._props) : [op.cr ?? 0, op.cg ?? 0, op.cb ?? 0, op.alpha ?? 255];
      word(4, q16(cx0)); word(5, q16(cy0)); word(6, q16(cx1)); word(7, q16(cy1));
      word(8, q16(r0)); word(9, q16(r1));
      word(10, c[0]); word(11, c[1]); word(12, c[2]); word(13, c[3]);
      word(14, BLEND_IDS[op.blend ?? 'normal'] ?? 0);
      word(15, 0);
      return true;
    }
    return false;
  }

  _encodeScene(ops, frameQ16) {
    const comp = this._composition;
    const hdr = new Int32Array(this._memory.buffer, this._scenePtr, 8);
    hdr[0] = comp.width;
    hdr[1] = comp.height;
    hdr[2] = Math.round(comp.fps * 1000);
    hdr[3] = 1000;
    hdr[4] = comp.durationInFrames;
    hdr[5] = 0;
    hdr[6] = 0;
    hdr[7] = 0;
    const maxOps = Math.floor((this._sceneMax - 32) / 64);
    const view = new Int32Array(this._memory.buffer, this._scenePtr + 32, maxOps * 16);
    let n = 0;
    for (let i = 0; i < ops.length; i++) {
      if (n >= maxOps) break;
      const op = ops[i];
      if (!op) continue;
      if (this._encodeOp(view, n * 16, op, frameQ16)) n++;
    }
    hdr[5] = n;
    this._lastRenderedOps = n;
    return n;
  }

  /**
   * Evaluate composition + encode Scene IR + rasterize inside WASM. Does not
   * present to the canvas. Returns { nOps, width, height, ms }.
   */
  evalFrame(frameQ16) {
    if (!this._wasm) throw new Error('engine not initialized');
    const t0 = performance.now();
    const comp = this._composition;
    const ops = this._evaluateOps(frameQ16);
    const n = this._encodeScene(ops, frameQ16);
    const ret = this._wasm.render_frame(this._scenePtr, frameQ16 | 0, comp.width, comp.height);
    if (ret !== 0) throw new Error(`render_frame failed with code ${ret}`);
    return { nOps: n, width: comp.width, height: comp.height, ms: performance.now() - t0 };
  }

  _fbBytes() {
    const comp = this._composition;
    const byteLen = comp.width * comp.height * 4;
    if (!this._fbViewCache || this._fbViewCache.buffer !== this._memory.buffer || this._fbViewCache.byteLength !== byteLen) {
      this._fbViewCache = new Uint8Array(this._memory.buffer, this._fbPtr, byteLen);
    }
    return this._fbViewCache;
  }

  present() {
    const comp = this._composition;
    if (!comp) return;
    const bytes = this._fbBytes();
    if (this._backend === 'webgpu' && this._webgpu) {
      this._webgpuEnsureTarget(comp.width, comp.height);
      const g = this._webgpu;
      g.device.queue.writeTexture(
        { texture: g.texture },
        bytes,
        { bytesPerRow: comp.width * 4, rowsPerImage: comp.height },
        { width: comp.width, height: comp.height }
      );
      const encoder = g.device.createCommandEncoder();
      const currentView = g.gctx.getCurrentTexture().createView();
      const pass = encoder.beginRenderPass({
        colorAttachments: [
          {
            view: currentView,
            clearValue: { r: 0, g: 0, b: 0, a: 0 },
            loadOp: 'clear',
            storeOp: 'store',
          },
        ],
      });
      pass.setPipeline(g.pipeline);
      pass.setBindGroup(0, g.bindGroup);
      pass.draw(3);
      pass.end();
      g.device.queue.submit([encoder.finish()]);
      this._lastPresentAt = performance.now();
      return;
    }
    if (this._ctx2d) {
      let clamped;
      if (!this._clampedCache || this._clampedCache.buffer !== this._memory.buffer || this._clampedCache.byteLength !== bytes.byteLength) {
        this._clampedCache = new Uint8ClampedArray(this._memory.buffer, this._fbPtr, bytes.byteLength);
      }
      clamped = this._clampedCache;
      const img = new ImageData(clamped, comp.width, comp.height);
      this._ctx2d.putImageData(img, 0, 0);
      this._lastPresentAt = performance.now();
    }
  }

  _renderFrameAt(frameQ16, present) {
    const res = this.evalFrame(frameQ16);
    if (present) this.present();
    return res;
  }

  _renderCurrent() {
    if (!this._initialized) return;
    this._renderFrameAt(this._frame << 16, true);
  }

  /** Render + present a specific frame synchronously (used by seekTo/tests). */
  renderFrameNow(frame, { present = true } = {}) {
    if (!this._initialized) return null;
    const comp = this._composition;
    const f = clamp(Math.round(frame), 0, Math.max(0, comp.durationInFrames - 1));
    this._frame = f;
    this._playhead = f;
    return this._renderFrameAt(f << 16, present);
  }

  // ---- PlayerRef API ----
  getCurrentFrame() {
    return this._frame;
  }

  isPlaying() {
    return this._playing;
  }

  getVideoConfig() {
    const c = this._composition;
    return { width: c.width, height: c.height, fps: c.fps, durationInFrames: c.durationInFrames, id: c.compositionId };
  }

  seekTo(frame) {
    const comp = this._composition;
    if (!comp || !this._initialized) return;
    const dur = comp.durationInFrames;
    const f = clamp(Math.round(frame), 0, Math.max(0, dur - 1));
    this._frame = f;
    this._playhead = f;
    if (this._playing) {
      this._anchorFrame = f;
      this._anchorWall = performance.now();
    }
    this._renderFrameAt(f << 16, true);
    this._postAudioState();
    this._emit('seeked', { frame: f });
    this._emit('frameupdate', { frame: f });
  }

  play() {
    if (!this._initialized || this._playing) return;
    const comp = this._composition;
    if (!comp || comp.durationInFrames <= 0) return;
    if (!this._loop && this._frame >= comp.durationInFrames - 1) {
      this._frame = 0;
      this._playhead = 0;
      this._renderFrameAt(0, true);
    }
    this._playing = true;
    this._anchorFrame = this._playhead;
    this._anchorWall = performance.now();
    this._emit('play', {});
    this._ensureAudio();
    this._postAudioState();
    const tick = (now) => {
      if (!this._playing || this._disposed) return;
      this._tick(now);
      if (this._playing) this._rafId = requestAnimationFrame(tick);
    };
    this._rafId = requestAnimationFrame(tick);
  }

  _tick(now) {
    const comp = this._composition;
    const dur = comp.durationInFrames;
    const elapsed = ((now - this._anchorWall) / 1000) * this._playbackRate * comp.fps;
    let raw = this._anchorFrame + elapsed;
    let ended = false;
    let f;
    if (this._loop) {
      raw = ((raw % dur) + dur) % dur;
      f = Math.floor(raw);
      this._playhead = raw;
    } else {
      if (raw >= dur - 1) {
        raw = dur - 1;
        ended = true;
      }
      f = Math.floor(raw);
      this._playhead = raw;
    }
    if (f !== this._frame) {
      this._frame = f;
      this._renderFrameAt(f << 16, true);
      this._emit('frameupdate', { frame: f });
    }
    if (ended) {
      this._playing = false;
      if (this._rafId) cancelAnimationFrame(this._rafId);
      this._rafId = 0;
      this._postAudioState();
      this._emit('ended', { frame: f });
    }
  }

  pause() {
    if (!this._playing) return;
    this._playing = false;
    if (this._rafId) cancelAnimationFrame(this._rafId);
    this._rafId = 0;
    if (this._initialized) this._frame = Math.floor(this._playhead + 1e-9);
    this._postAudioState();
    this._emit('pause', {});
  }

  toggle() {
    if (this._playing) this.pause();
    else this.play();
  }

  setPlaybackRate(rate) {
    const r = Number(rate);
    if (!(r > 0)) return;
    if (this._playing) {
      this._anchorFrame = this._playhead;
      this._anchorWall = performance.now();
    }
    this._playbackRate = r;
    this._emit('ratechange', { playbackRate: r });
  }

  getPlaybackRate() {
    return this._playbackRate;
  }

  setVolume(v) {
    const vol = clamp(Number(v), 0, 1);
    this._volume = vol;
    if (this._audio?.gain) {
      try {
        this._audio.gain.gain.value = this._muted ? 0 : vol;
      } catch {}
    }
    return vol;
  }

  getVolume() {
    return this._volume;
  }

  setMuted(m) {
    this._muted = !!m;
    if (this._audio?.gain) {
      try {
        this._audio.gain.gain.value = this._muted ? 0 : this._volume;
      } catch {}
    }
    this._opts.muted = this._muted;
  }

  isMuted() {
    return this._muted;
  }

  setLoop(l) {
    this._loop = !!l;
    this._opts.loop = this._loop;
  }

  setAutoSize(v) {
    this._autoSize = !!v;
  }

  async requestFullscreen() {
    const target = this._opts.eventTarget ?? this._canvas;
    if (target && typeof target.requestFullscreen === 'function') {
      return target.requestFullscreen();
    }
    throw new Error('requestFullscreen not available');
  }

  async exitFullscreen() {
    if (typeof document !== 'undefined' && document.exitFullscreen) {
      return document.exitFullscreen();
    }
  }

  // ---- Audio (AudioWorklet + GainNode) ----
  _ensureAudio() {
    if (this._audio || this._audioReadyPromise) return this._audioReadyPromise;
    if (typeof AudioContext === 'undefined' || typeof AudioWorkletNode === 'undefined') return null;
    this._audioReadyPromise = (async () => {
      try {
        const ctx = new AudioContext();
        this._audioContext = ctx;
        const gain = ctx.createGain();
        gain.gain.value = this._muted ? 0 : this._volume;
        gain.connect(ctx.destination);
        const blob = new Blob([AUDIO_WORKLET_CODE], { type: 'application/javascript' });
        const url = URL.createObjectURL(blob);
        this._audioBlobUrl = url;
        await ctx.audioWorklet.addModule(url);
        const node = new AudioWorkletNode(ctx, 'rattle-timeline-processor', {
          numberOfInputs: 0,
          numberOfOutputs: 1,
          outputChannelCount: [2],
        });
        node.connect(gain);
        if (ctx.state === 'suspended') {
          try {
            await ctx.resume();
          } catch {}
        }
        this._audio = { ctx, gain, node, workletLoaded: true };
        this._postAudioState();
        return this._audio;
      } catch (e) {
        this._audioError = String(e);
        return null;
      }
    })();
    return this._audioReadyPromise;
  }

  _postAudioState() {
    if (!this._audio?.node) return;
    try {
      this._audio.node.port.postMessage({ type: 'state', playing: this._playing, frame: this._frame });
    } catch {}
  }

  getAudioInfo() {
    return {
      contextState: this._audio?.ctx?.state ?? this._audioContext?.state ?? 'none',
      workletLoaded: !!this._audio?.workletLoaded,
      gainValue: this._audio?.gain?.gain?.value ?? null,
      volume: this._volume,
      muted: this._muted,
      error: this._audioError ?? null,
    };
  }

  // ---- Textures ----
  uploadTexture(id, width, height, rgba) {
    if (!this._wasm) return false;
    const data = rgba instanceof Uint8Array ? rgba : new Uint8Array(rgba);
    if (data.length !== width * height * 4) {
      throw new Error(`uploadTexture: expected ${width * height * 4} bytes, got ${data.length}`);
    }
    const ptr = this._wasm.tex_alloc(id, width, height);
    if (!ptr) return false;
    const view = new Uint8Array(this._memory.buffer, ptr, data.length);
    view.set(data);
    this._textureReady.add(id);
    return true;
  }

  async loadTexture(id, url) {
    const res = await fetch(url);
    const blob = await res.blob();
    const bmp = await createImageBitmap(blob);
    const c = new OffscreenCanvas(bmp.width, bmp.height);
    const ctx = c.getContext('2d');
    ctx.drawImage(bmp, 0, 0);
    const img = ctx.getImageData(0, 0, bmp.width, bmp.height);
    bmp.close?.();
    return this.uploadTexture(id, bmp.width, bmp.height, new Uint8Array(img.data));
  }

  resetTextures() {
    if (this._wasm) this._wasm.tex_reset();
    this._textureReady.clear();
  }

  // ---- Diagnostics / test hooks ----
  getBackend() {
    return this._backend;
  }

  getBackendInfo() {
    return {
      backend: this._backend,
      webgpuTried: !!this._webgpuTried,
      webgpuAvailable: !!this._webgpu,
      webgpuError: this._webgpuError ?? null,
      adapter: this._webgpu?.adapterInfo ?? this._webgpuDiag?.adapterInfo ?? null,
      webgpuAdapterAvailable: !!this._webgpuDiag?.adapterAvailable,
      webgpuProbePassed: this._webgpuDiag?.probePassed ?? null,
      fallbackReason: this._webgpuDiag?.fallbackReason ?? null,
      canvasSize: { width: this._canvas.width, height: this._canvas.height },
    };
  }

  readPixels() {
    if (!this._wasm) return null;
    const comp = this._composition;
    const len = comp.width * comp.height * 4;
    return new Uint8Array(this._memory.buffer, this._fbPtr, len);
  }

  getPixel(x, y) {
    const comp = this._composition;
    const bytes = this.readPixels();
    const i = (y * comp.width + x) * 4;
    return [bytes[i], bytes[i + 1], bytes[i + 2], bytes[i + 3]];
  }

  /** FNV-1a 32-bit hash of the WASM framebuffer (RGBA bytes). */
  getFrameHash() {
    const bytes = this.readPixels();
    if (!bytes) return 0;
    let h = 0x811c9dc5;
    const n = bytes.length;
    for (let i = 0; i < n; i++) {
      h ^= bytes[i];
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h >>> 0;
  }

  /** Async hash of the *presented canvas* pixels (Canvas2D or WebGPU). */
  async getCanvasHash() {
    if (this._backend === 'canvas2d' && this._ctx2d) {
      const comp = this._composition;
      const img = this._ctx2d.getImageData(0, 0, comp.width, comp.height);
      let h = 0x811c9dc5;
      const d = img.data;
      for (let i = 0; i < d.length; i++) {
        h ^= d[i];
        h = Math.imul(h, 0x01000193) >>> 0;
      }
      return h >>> 0;
    }
    if (this._backend === 'webgpu' && typeof createImageBitmap === 'function') {
      const bmp = await createImageBitmap(this._canvas);
      const c = new OffscreenCanvas(bmp.width, bmp.height);
      const ctx = c.getContext('2d');
      ctx.drawImage(bmp, 0, 0);
      const img = ctx.getImageData(0, 0, bmp.width, bmp.height);
      bmp.close?.();
      let h = 0x811c9dc5;
      const d = img.data;
      for (let i = 0; i < d.length; i++) {
        h ^= d[i];
        h = Math.imul(h, 0x01000193) >>> 0;
      }
      return h >>> 0;
    }
    return 0;
  }

  async canvasIsNonBlank() {
    if (this._backend === 'canvas2d' && this._ctx2d) {
      const comp = this._composition;
      const img = this._ctx2d.getImageData(0, 0, comp.width, comp.height);
      for (let i = 0; i < img.data.length; i += 4 * 97) {
        if (img.data[i] || img.data[i + 1] || img.data[i + 2] || img.data[i + 3]) return true;
      }
      return false;
    }
    try {
      const bmp = await createImageBitmap(this._canvas);
      const c = new OffscreenCanvas(bmp.width, bmp.height);
      const ctx = c.getContext('2d');
      ctx.drawImage(bmp, 0, 0);
      const img = ctx.getImageData(0, 0, bmp.width, bmp.height);
      bmp.close?.();
      for (let i = 0; i < img.data.length; i += 4 * 97) {
        if (img.data[i] || img.data[i + 1] || img.data[i + 2] || img.data[i + 3]) return true;
      }
      return false;
    } catch {
      return false;
    }
  }

  getLastResize() {
    return this._lastResize;
  }

  dispose() {
    if (this._disposed) return;
    this._disposed = true;
    this._playing = false;
    if (this._rafId) cancelAnimationFrame(this._rafId);
    this._rafId = 0;
    try {
      this._resizeObserver?.disconnect();
    } catch {}
    try {
      if (this._audioBlobUrl) URL.revokeObjectURL(this._audioBlobUrl);
      this._audio?.node?.disconnect?.();
      this._audio?.gain?.disconnect?.();
      this._audio?.ctx?.close?.();
    } catch {}
    try {
      this._webgpu?.texture?.destroy?.();
      this._webgpu?.device?.destroy?.();
    } catch {}
    this._emitter._listeners.clear();
    this._emitter._detailListeners?.clear();
  }
}

export async function createPlayerCore(options) {
  const core = new RattlePlayerCore(options);
  await core._init();
  return core;
}

/**
 * Validate the real WebGPU render pipeline (WGSL fullscreen textured quad,
 * rgba8unorm source texture, premultiplied output) by rendering into an
 * offscreen texture and reading the pixels back through a GPU buffer.
 * Independent of canvas presentation, so it also proves the pipeline works
 * on headless SwiftShader where WebGPU canvas compositing is unavailable.
 */
export async function validateWebGpuPipeline({ width = 64, height = 64 } = {}) {
  if (typeof navigator === 'undefined' || !navigator.gpu) {
    return { ok: false, reason: 'navigator.gpu unavailable' };
  }
  const adapter = await navigator.gpu.requestAdapter({ powerPreference: 'low-power' });
  if (!adapter) return { ok: false, reason: 'no WebGPU adapter' };
  const adapterInfo = adapter.info
    ? { vendor: adapter.info.vendor, architecture: adapter.info.architecture, device: adapter.info.device, description: adapter.info.description }
    : null;
  const device = await adapter.requestDevice();
  const format = 'rgba8unorm';
  device.pushErrorScope('validation');
  const module = device.createShaderModule({ code: WEBGPU_WGSL });
  const pipeline = device.createRenderPipeline({
    layout: 'auto',
    vertex: { module, entryPoint: 'vs' },
    fragment: { module, entryPoint: 'fs', targets: [{ format }] },
    primitive: { topology: 'triangle-list' },
  });
  const sampler = device.createSampler({ magFilter: 'linear', minFilter: 'linear' });
  const src = new Uint8Array(width * height * 4);
  // Left half opaque (200,100,50,255); right half semi-transparent (40,80,220,128).
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = (y * width + x) * 4;
      if (x < width / 2) {
        src[i] = 200; src[i + 1] = 100; src[i + 2] = 50; src[i + 3] = 255;
      } else {
        src[i] = 40; src[i + 1] = 80; src[i + 2] = 220; src[i + 3] = 128;
      }
    }
  }
  const srcTex = device.createTexture({
    size: [width, height],
    format,
    usage: GPUTextureUsage.TEXTURE_BINDING | GPUTextureUsage.COPY_DST,
  });
  device.queue.writeTexture(
    { texture: srcTex },
    src,
    { bytesPerRow: width * 4, rowsPerImage: height },
    { width, height }
  );
  const bindGroup = device.createBindGroup({
    layout: pipeline.getBindGroupLayout(0),
    entries: [
      { binding: 0, resource: sampler },
      { binding: 1, resource: srcTex.createView() },
    ],
  });
  const dstTex = device.createTexture({
    size: [width, height],
    format,
    usage: GPUTextureUsage.RENDER_ATTACHMENT | GPUTextureUsage.COPY_SRC,
  });
  const bytesPerRow = Math.ceil((width * 4) / 256) * 256;
  const readBuf = device.createBuffer({
    size: bytesPerRow * height,
    usage: GPUBufferUsage.COPY_DST | GPUBufferUsage.MAP_READ,
  });
  const enc = device.createCommandEncoder();
  const pass = enc.beginRenderPass({
    colorAttachments: [
      {
        view: dstTex.createView(),
        clearValue: { r: 0, g: 0, b: 0, a: 0 },
        loadOp: 'clear',
        storeOp: 'store',
      },
    ],
  });
  pass.setPipeline(pipeline);
  pass.setBindGroup(0, bindGroup);
  pass.draw(3);
  pass.end();
  enc.copyTextureToBuffer(
    { texture: dstTex },
    { buffer: readBuf, bytesPerRow, rowsPerImage: height },
    { width, height }
  );
  device.queue.submit([enc.finish()]);
  const validationErr = await device.popErrorScope();
  await readBuf.mapAsync(GPUMapMode.READ);
  const mapped = readBuf.getMappedRange();
  const data = new Uint8Array(mapped.slice(0));
  readBuf.unmap();
  const at = (x, y) => {
    const i = y * bytesPerRow + x * 4;
    return [data[i], data[i + 1], data[i + 2], data[i + 3]];
  };
  const left = at(8, 8);
  const right = at(width - 8, 8);
  const expectedLeft = [200, 100, 50, 255];
  // Shader outputs premultiplied: rgb * a
  const expectedRight = [
    Math.round((40 * 128) / 255),
    Math.round((80 * 128) / 255),
    Math.round((220 * 128) / 255),
    128,
  ];
  const close = (a, b, tol) => a.every((v, i) => Math.abs(v - b[i]) <= tol);
  const ok =
    !validationErr &&
    close(left, expectedLeft, 2) &&
    close(right, expectedRight, 4);
  srcTex.destroy();
  dstTex.destroy();
  readBuf.destroy();
  device.destroy?.();
  return {
    ok,
    adapterInfo,
    format,
    left,
    expectedLeft,
    right,
    expectedRight,
    validationError: validationErr ? String(validationErr.message ?? validationErr) : null,
    width,
    height,
  };
}
