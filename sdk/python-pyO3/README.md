# remotion-rattle Python SDKs

Two Python bindings ship in this repository, sharing the same native C-ABI
library (`build/lib/libremotion_rattle.so`):

| Binding | Path | How it calls the engine | Best for |
|---|---|---|---|
| ctypes wrapper (`remotion_rattle`) | `sdk/python/remotion_rattle/` | `ctypes.CDLL` into `libremotion_rattle.so` from pure Python 3 stdlib | Zero-build installs, full API (`render_still`, `render_media`, `get_compositions`, `CancelSignal`) |
| PyO3 native extension (`remotion_rattle_py`) | `sdk/python-pyO3/` | Rust `cdylib` with `pyo3` `abi3-py39` stable ABI, direct `extern "C"` calls into `libremotion_rattle.so` | Native in-process calls without ctypes overhead; returns Python `bytes` directly |

## ctypes SDK (`sdk/python/`)

```bash
PYTHONPATH=sdk/python python3 - <<'PY'
from remotion_rattle import render_still, get_compositions, render_media
scene = "CONFIG 320 180 30 4\nBG 0 4 10 20 40 30 50 70\nRECT 0 4 20 20 20 20 280 140 12 220 70 40 255 1\n"
open("still.png", "wb").write(render_still(scene))
print(get_compositions(scene))
# render_media("scene.rscene", "out.mp4", codec="h264")
PY
```

Requires `build/lib/libremotion_rattle.so` (or `REMOTION_RATTLE_LIB`).

## PyO3 extension (`sdk/python-pyO3/`)

Build (fetches `pyo3` once, then offline builds work):

```bash
cd sdk/python-pyO3
PATH=/opt/cargo/bin:$PATH cargo build --release
cp target/release/libremotion_rattle_py.so remotion_rattle_py.abi3.so
LD_LIBRARY_PATH=/home/antigravity/remotion-rattle/build/lib python3 test_pyo3.py
```

The crate also records an rpath to `build/lib`, so `import remotion_rattle_py`
works directly from `sdk/python-pyO3/` (stable ABI `abi3-py39`, loadable by
Python 3.9+ including Python 3.12 without linking `libpython`).

```python
import remotion_rattle_py as m
print(m.version())
png = m.render_still_png(scene)                 # PNG bytes (native, no subprocess beyond ELF render)
w, h, rgb = m.render_still_raw(scene, frame=0)  # RGB24 bytes
comps = m.get_compositions(scene)               # [{"id": "main", "width": ..., ...}]
m.render_media("scene.rscene", "out.mp4", codec="h264", frame_range=(0, 5), muted=True)
```

`render_still_png(scene, frame=0, asset_root=None)` raises `ValueError` with the
engine's structured NDJSON diagnostics on invalid scenes; the native buffers are
freed with `rr_free` via a Rust `Drop` guard so they never leak on error.

`render_media(scene_or_path, out_path, codec="h264", frame_range=None, muted=False)`
streams raw RGB24 from the native ELF directly into `ffmpeg -nostdin` stdin
(no raw temp files) and returns the output path. Supported codecs: `h264`,
`vp9`, `h265`.
