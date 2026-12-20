// JS ESM RenderBarrier (`delayRender`, `continueRender`, `cancelRender`) for Tier A TSX runtime & <Player>.
// Deterministic frame kernel runs only after all pending handles resolve, never on cancel or timeout.
export class RenderBarrierError extends Error {
  constructor(code, message, handles = []) {
    super(message);
    this.name = 'RenderBarrierError';
    this.code = code;
    this.handles = handles;
  }
  toJSON() {
    return { code: this.code, message: this.message, handles: this.handles };
  }
}

export class RenderBarrier {
  constructor({ defaultTimeoutMs = 30000, signal } = {}) {
    this.defaultTimeoutMs = defaultTimeoutMs;
    this.handles = new Map();
    this.nextId = 1;
    this.cancelledAll = null;
    this.cancelledList = [];
    this.signal = signal || null;
    this._waiters = [];
  }

  _notify() {
    const ws = this._waiters.splice(0);
    for (const w of ws) w();
  }

  delayRender(label = '') {
    if (this.signal && this.signal.aborted) {
      throw new RenderBarrierError('ERR_RENDER_CANCELLED', 'AbortSignal already aborted');
    }
    if (this.cancelledAll !== null) {
      throw new RenderBarrierError('ERR_RENDER_CANCELLED', `barrier already cancelled: ${this.cancelledAll}`);
    }
    const id = this.nextId++;
    this.handles.set(id, { handle_id: id, label: String(label || `delayRender-${id}`), started: performance.now() });
    return id;
  }

  continueRender(id) {
    if (!this.handles.has(id)) return false;
    this.handles.delete(id);
    this._notify();
    return true;
  }

  cancelRender(id = null, error = 'cancelRender() called') {
    let n = 0;
    const errStr = String(error);
    if (id === null) {
      for (const h of this.handles.values()) {
        this.cancelledList.push({ handle_id: h.handle_id, label: h.label, state: 'Cancelled', error: errStr });
      }
      n = this.handles.size;
      this.handles.clear();
      this.cancelledAll = errStr;
    } else if (this.handles.has(id)) {
      const h = this.handles.get(id);
      this.cancelledList.push({ handle_id: h.handle_id, label: h.label, state: 'Cancelled', error: errStr });
      this.handles.delete(id);
      n = 1;
    }
    this._lastCancelError = errStr;
    this._notify();
    return n;
  }

  pendingCount() { return this.handles.size; }

  activeHandles() {
    const now = performance.now();
    return [...this.handles.values()].map(h => ({
      handle_id: h.handle_id, label: h.label, age_ms: now - h.started, state: 'Pending',
    }));
  }

  async waitForAll(timeoutMs = this.defaultTimeoutMs) {
    const deadline = performance.now() + timeoutMs;
    while (true) {
      if (this.signal && this.signal.aborted) {
        throw new RenderBarrierError('ERR_RENDER_CANCELLED', 'Render aborted via AbortSignal', this.activeHandles());
      }
      if (this.cancelledAll !== null || this.cancelledList.length > 0) {
        const msg = this.cancelledAll || this.cancelledList[this.cancelledList.length - 1].error || 'cancelled';
        throw new RenderBarrierError('ERR_RENDER_CANCELLED', `Render cancelled: ${msg}`, this.cancelledList.slice());
      }
      if (this.handles.size === 0) {
        return { ok: true };
      }
      const remaining = deadline - performance.now();
      if (remaining <= 0) {
        const timedOut = this.activeHandles();
        for (const h of timedOut) this.handles.delete(h.handle_id);
        const desc = timedOut.map(h => `#${h.handle_id} (${h.label})`).join(', ');
        throw new RenderBarrierError('ERR_RENDER_TIMEOUT', `delayRender timed out after ${timeoutMs} ms on handles: ${desc}`, timedOut);
      }
      await new Promise(resolve => {
        const t = setTimeout(() => { resolve(); }, Math.min(remaining, 50));
        this._waiters.push(() => { clearTimeout(t); resolve(); });
        if (this.signal) {
          this.signal.addEventListener('abort', () => { clearTimeout(t); resolve(); }, { once: true });
        }
      });
    }
  }
}

export async function renderFrameWithBarriers(barrier, frameFn, frame) {
  await barrier.waitForAll();
  return frameFn(frame);
}
