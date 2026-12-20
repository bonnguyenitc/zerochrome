#!/usr/bin/env python3
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from render_barrier import RenderBarrier, RenderBarrierError, render_frame_with_barriers  # noqa: E402

results = []
def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {json.dumps(detail)[:400]}" if detail != "" else ""), flush=True)


def deterministic_kernel(frame_q16):
    # Pure deterministic mock kernel (computes fixed-point pseudo-pixels from frame_q16)
    return hashlib.sha256(f"kernel:{frame_q16}".encode()).hexdigest()


def main():
    # 1. Concurrent delayed handle resolution before pure kernel runs
    b = RenderBarrier(default_timeout_ms=2000)
    calls = []
    handles = [b.delay_render(f"fetch-{i}") for i in range(4)]
    def worker(i):
        time.sleep(0.02 * (i + 1))
        b.continue_render(handles[i])
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads: t.start()
    res = render_frame_with_barriers(b, lambda f: (calls.append(f), deterministic_kernel(f))[1], 65536 * 7, timeout_ms=2000)
    for t in threads: t.join()
    check("delayRender handles from 4 threads resolve before kernel runs once",
          res == deterministic_kernel(7 * 65536) and calls == [7 * 65536] and b.pending_count() == 0,
          {"calls": calls, "pending": b.pending_count(), "total_delayed": b.total_delayed, "total_continued": b.total_continued})

    # 2. Cancel path -> pure kernel NEVER invoked
    b2 = RenderBarrier(default_timeout_ms=500)
    c_calls = []
    h_cancel = b2.delay_render("video-mp4-decode")
    b2.cancel_render(h_cancel, "network 404 fetching mp4")
    try:
        render_frame_with_barriers(b2, lambda f: c_calls.append(f), 0, timeout_ms=500)
        raised = None
    except RenderBarrierError as e:
        raised = e.to_dict()
    check("cancelRender aborts frame BEFORE deterministic kernel invocation with ERR_RENDER_CANCELLED",
          raised is not None and raised["code"] == "ERR_RENDER_CANCELLED" and len(c_calls) == 0,
          {"error": raised, "kernel_calls": len(c_calls)})

    # 3. Timeout path -> exact handle label & timing bounds & zero kernel invocations
    b3 = RenderBarrier(default_timeout_ms=120)
    t_calls = []
    h_stuck = b3.delay_render("google-font-woff2-download")
    t0 = time.monotonic()
    try:
        render_frame_with_barriers(b3, lambda f: t_calls.append(f), 0, timeout_ms=120)
        t_err = None
    except RenderBarrierError as e:
        t_err = e.to_dict()
    dt_ms = (time.monotonic() - t0) * 1000.0
    check("stuck delayRender times out within bounded time with handle label diagnostics and never runs kernel",
          t_err is not None and t_err["code"] == "ERR_RENDER_TIMEOUT"
          and any("google-font-woff2-download" in h["label"] for h in t_err["handles"])
          and 95.0 <= dt_ms <= 400.0 and len(t_calls) == 0 and b3.pending_count() == 0,
          {"elapsed_ms": round(dt_ms, 1), "code": t_err["code"] if t_err else None, "handles": t_err["handles"] if t_err else None})

    # 4. Cancel-all while waiting thread blocked -> prompt wake
    b4 = RenderBarrier(default_timeout_ms=2000)
    for i in range(5):
        b4.delay_render(f"chunk-{i}")
    out_box = []
    def wait_thread():
        try:
            render_frame_with_barriers(b4, deterministic_kernel, 10)
            out_box.append("unexpected-ok")
        except RenderBarrierError as e:
            out_box.append(e.code)
    th = threading.Thread(target=wait_thread)
    th.start()
    time.sleep(0.05)
    b4.cancel_render(None, "user pressed stop")
    th.join(timeout=2.0)
    check("cancel_render(None) wakes blocked wait_all promptly with ERR_RENDER_CANCELLED",
          not th.is_alive() and out_box == ["ERR_RENDER_CANCELLED"] and b4.pending_count() == 0, out_box)

    # 5. 300-frame render loop with per-frame handles -> zero handle leak, bit-exact hashes vs baseline
    b5 = RenderBarrier(default_timeout_ms=1000)
    hashes = []
    for f in range(300):
        ids = [b5.delay_render(f"f{f}-asset{k}") for k in range(4)]
        for hid in ids:
            b5.continue_render(hid)
        hashes.append(render_frame_with_barriers(b5, deterministic_kernel, f * 65536))
    expected = [deterministic_kernel(f * 65536) for f in range(300)]
    check("300 frames x 4 handles leaves 0 leaked handles and bit-exact deterministic frame hashes",
          b5.pending_count() == 0 and hashes == expected and b5.total_delayed == 1200 and b5.total_continued == 1200,
          {"pending": b5.pending_count(), "total_delayed": b5.total_delayed, "done_ring_size": len(b5._done_recent)})

    # 6. JS ESM RenderBarrier test in Node
    js_test = """
import { RenderBarrier, RenderBarrierError, renderFrameWithBarriers } from './render_barrier.mjs';
const out = {};
{
  const b = new RenderBarrier({ defaultTimeoutMs: 2000 });
  let calls = 0;
  const h1 = b.delayRender('font-a');
  const h2 = b.delayRender('font-b');
  setTimeout(() => b.continueRender(h1), 15);
  setTimeout(() => b.continueRender(h2), 30);
  const r = await renderFrameWithBarriers(b, (f) => { calls++; return f * 2; }, 21);
  out.happy = { r, calls, pending: b.pendingCount() };
}
{
  const b = new RenderBarrier({ defaultTimeoutMs: 500 });
  let calls = 0;
  const h = b.delayRender('cancel-me');
  setTimeout(() => b.cancelRender(h, 'bad asset'), 10);
  try { await renderFrameWithBarriers(b, () => { calls++; }, 1); out.cancelOk = false; }
  catch (e) { out.cancelOk = e instanceof RenderBarrierError && e.code === 'ERR_RENDER_CANCELLED' && calls === 0; }
}
{
  const b = new RenderBarrier({ defaultTimeoutMs: 60 });
  b.delayRender('never-resolves');
  const t0 = performance.now();
  try { await b.waitForAll(60); out.timeoutOk = false; }
  catch (e) { const dt = performance.now() - t0; out.timeoutOk = e.code === 'ERR_RENDER_TIMEOUT' && dt >= 45 && dt < 250; }
}
console.log(JSON.stringify(out));
"""
    rp = os.path.join(HERE, "node_barrier_check.mjs")
    open(rp, "w").write(js_test)
    rn = subprocess.run(["node", rp], cwd=HERE, capture_output=True, text=True, timeout=30)
    assert rn.returncode == 0, rn.stderr
    jout = json.loads(rn.stdout)
    check("JS ESM RenderBarrier happy/cancel/timeout contracts pass in Node",
          jout["happy"] == {"r": 42, "calls": 1, "pending": 0} and jout["cancelOk"] and jout["timeoutOk"], jout)

    passed = sum(1 for x in results if x)
    print(f"=== RENDER BARRIER: {passed}/{len(results)} passed ===")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
