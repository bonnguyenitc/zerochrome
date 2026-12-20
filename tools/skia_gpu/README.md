# tools/skia_gpu — Skia Display List IR + SkSL VM + wgpu Vulkan backend

Owner: P3-SKIA-GPU.  Everything in this directory is self-contained.

## Layout

| Path | Purpose |
|---|---|
| `skia_ir.py` | Skia-compatible Display List IR (`skia-ir-v1`), CPU rasterizer bindings, gradients, layers, clips, filters, stroke, blends, `.rscene` export |
| `sksl.py` | SkSL subset tokenizer/parser/AST interpreter/reference + bytecode compiler + static stack verifier + ctypes VM wrapper |
| `c/skia_raster.c` | Scanline AA coverage rasterizer (nonzero/evenodd, vertical supersampling) + separable Gaussian blur |
| `c/sksl_vm.c` | Stack bytecode VM executing compiled SkSL per pixel into RGBA8 |
| `build/librr_skia.so` | Compiled C shared lib (`./build.sh`) |
| `wgpu_backend/` | Rust `wgpu` 24 project: real Vulkan compute (gradient, blur, swirl plasma) + render (z-buffered colored triangles) pipelines |
| `wgpu_backend/target/release/librr_wgpu.so` | cdylib C ABI (`rr_gpu_*`), `rr_wgpu_cli` CLI (`--selftest`) |
| `test_skia_gpu.py` | Full verification suite + PNG output (`/tmp/skia_test_out/`) |

## Build

```bash
cd tools/skia_gpu
./build.sh                              # gcc -O3 -shared -> build/librr_skia.so
export PATH=/opt/cargo/bin:$PATH
cd wgpu_backend && cargo build --release && cd ..
python3 test_skia_gpu.py
```

## Display List IR (`skia-ir-v1`)

JSON-serialisable dict:

```json
{"schema": "skia-ir-v1", "width": 1280, "height": 720,
 "clear": "#0b0e1a",
 "commands": [{"cmd": "DrawRect", "rect": [x, y, w, h], "paint": {...}}]}
```

- `DisplayList.sha256()` = SHA-256 of canonical JSON (`sort_keys`, compact separators).
- Evaluation is functional/stateless: `render_rgba(dl, frame, fps, time)` builds a fresh
  float32 premultiplied RGBA canvas per call; display lists are never mutated.
- Commands: `Save`, `Restore`, `Translate(x,y)`, `Scale(sx,sy)`, `Rotate(deg,cx,cy)`,
  `Skew(sx,sy)`, `Concat(matrix)` (6-float `[a,b,c,d,tx,ty]` or 9/3x3 row-major),
  `ClipRect(rect, clipOp='intersect'|'difference', antialias)`,
  `ClipPath(path|points, clipOp, fillType, antialias)`,
  `SaveLayer(bounds?, paint)`, `DrawRect`, `DrawRoundRect(rect, rx, ry)`,
  `DrawCircle(cx,cy,r)`, `DrawOval(rect)`, `DrawArc(oval, start, sweep, useCenter)`,
  `DrawPath(path_cmds, fillType='winding'|'evenOdd')`, `DrawLine(x0,y0,x1,y1)`,
  `DrawPoints(points)`.
- `path_cmds`: `['M',x,y]`, `['L',x,y]`, `['Q',x1,y1,x,y]`, `['C',x1,y1,x2,y2,x,y]`, `['Z']`
  (quadratics/cubics adaptively flattened; affine CTM applied before AA scanline fill).
- Paint keys: `color`, `alpha`, `style` (`fill`/`stroke`/`stroke_and_fill`),
  `strokeWidth`, `strokeCap` (`butt`/`round`/`square`), `strokeJoin`
  (`miter`/`round`/`bevel`), `strokeMiter`, `strokeDash` (`{intervals, phase}`),
  `antiAlias`, `blendMode` (21 modes: `srcOver src dst dstOver srcIn dstIn srcOut
  dstOut clear plus multiply screen overlay darken lighten colorDodge colorBurn
  hardLight softLight difference exclusion`), `colorFilter` (`colorMatrix` 4x5
  row-major on straight RGBA, `modeColor`, `luminanceToAlpha`), `maskFilter`
  (`blur` sigma), `imageFilter` (`blur(sigmaX,sigmaY)`, `dropShadow(dx,dy,sigma,color)`),
  and `shader`.
- Shaders: `color`, `linearGradient(start,end,colors,positions?,tileMode=clamp|repeat|mirror)`,
  `radialGradient(center,radius,...)`, `sweepGradient(center,colors,positions?,startAngle?,endAngle?)`,
  `sksl(source, uniforms?, timeScale?, timeOffset?, localMatrix?)`.
- Clips accumulate into a float32 coverage mask (`intersect` multiplies by coverage,
  `difference` multiplies by `1-coverage`); nested clips and holes work.
- `SaveLayer` spawns a real offscreen premultiplied layer; on `Restore` the layer paint's
  image/mask/color filters, alpha, and blend mode are applied at group level (no
  per-shape double alpha).
- Strokes are outlined as a union of consistently oriented convex pieces (segment quads,
  round/bevel/miter joins with miter limit, butt/round/square caps, dashed subpaths)
  filled nonzero — smooth AA strokes of arbitrary paths.
- `to_rscene_at_frame(dl, frame, ...)` exports solid rect/rounded-rect/circle/point
  primitives (paths approximated by transformed bbox; shaders/filters skipped) for the
  native `build/remotion-rattle` ELF (`.rscene`).

## SkSL subset (`sksl.py` + `c/sksl_vm.c`)

- Types: `float`/`half`/`int`/`bool`, `float2/3/4`, `half2/3/4`, `vec2/3/4`, `void`
  (void is only valid as a helper function return type).
- Top level: `uniform <type> <name> [= const_expr];` declarations (defaults optional;
  omitted uniforms use their declared default, or `0` if none), any number of
  user-defined helper functions (in any order, forward references ok), and one
  `vec4-ish main(vec2 p)`.
- User-defined helper functions: typed value parameters (scalar/vector, scalar args
  broadcast to vector params), return types scalar/vector/`void`, local variables,
  `if/else`, `return expr;` / `return;` (void), constant-bound `for` (unrolled),
  and dynamic `while` loops (bounded to 4096 iterations in both interpreter and VM).
  Calls to other helpers work (nested calls, multiple call sites with isolated
  locals); helpers cannot see caller locals (only params/locals + uniforms/builtins).
  Recursion cycles (`A->B->A`) are rejected statically at parse time; bytecode
  compilation inlines helper ASTs at each call site (Option A, zero C VM changes)
  with fresh local slots, an exit-jump patch list, a compile-time inline depth cap
  of 32, slot cap 120, and code budget 200,000 instructions.
- Statements: var decls (`const` accepted), expr, `return`, `if/else`, blocks,
  constant-bound `for (int i = A; i < B; i++)` (compile-time unrolled, max 64 iters),
  `while (cond) ...` (runtime loop capped at 4096 iterations).
  `break`/`continue` are not supported (clean errors). `out`/`inout` parameters are
  not supported (value parameters + return values only).
- Expressions: arithmetic (component-wise, scalar broadcast), unary `- ! +`,
  comparisons, `&& ||`, ternary, `= += -= *= /=`, `++/--`, arbitrary 1..4-char
  swizzles (`.xyzw`/`.rgba`), single-component swizzle assignment (`col.r = 0.9`),
  constant indexing, constructors, calls to user helper functions, and builtins:
  `mix clamp min max abs floor ceil fract mod sign round trunc saturate step
  smoothstep sin cos tan asin acos atan(y,x) atan(x) sqrt pow exp exp2 log log2
  length distance dot normalize radians degrees`.
- Implicit builtin uniforms: `iResolution` (vec2 w,h), `iTime` (seconds), `iFrame`.
  Explicit declarations such as `uniform float2 iResolution; uniform float iTime;`
  are mapped to the same built-in `w,h`/time values when not overridden in the
  `uniforms` dict. User uniforms come from the `uniforms` dict; values may be
  `{"timeScale":k,"timeOffset":b}`. Resolution order: `uniforms` dict -> built-in
  iResolution/iTime/iFrame -> declared default initializer -> `0`.
- Pipeline: source -> tokens -> AST -> (a) float32-emulated AST interpreter reference
  (rounds every op to f32 and calls single-precision libm via ctypes so precision-
  sensitive hashes match the C VM), (b) bytecode compiler with static width checking
  + stack-depth control-flow verifier + helper inlining, (c) C VM (`librr_skia.so`).
  Opcodes: `CONST LOAD STORE UNIFORM COORD POP ADD SUB MUL DIV MOD NEG NOT LT LE GT
  GE EQ NE AND OR JMP JMP_IF_FALSE CALL RETURN SWIZZLE CTOR DUP` (32-byte instruction
  `int32 op,a,b,n; float f[4]`; values 4-lane f32 + width tag; 128 local/stack bounds
  checked; runtime errors return negative). Unused opcodes unchanged.
- Malformed shaders raise `SkslError` with line/col before any C execution; corrupted
  bytecode is rejected by `verify_bytecode`; handcrafted bad bytecode returns `< 0`
  from the VM without touching guard canaries.

## wgpu backend (`wgpu_backend/`, wgpu 24, Vulkan)

C ABI in `target/release/librr_wgpu.so`:

- `rr_gpu_init() -> i32` (1 on success; asserts Vulkan adapter)
- `rr_gpu_device_name(out, cap)`, `rr_gpu_info_json(out, cap)`
- `rr_gpu_linear_gradient(w,h,x0,y0,x1,y1,c0,c1,out)` — `c0/c1` packed `0xRRGGBBAA`
- `rr_gpu_blur_rgba(w,h,sigma,in_rgba,out_rgba)` — straight RGBA8 in/out; premultiplies
  internally, two WGSL compute passes (horizontal + vertical f32 vec4 storage buffers,
  clamp-to-edge, radius `ceil(3*sigma)` capped 32), unpremultiplies on CPU readback.
- `rr_gpu_swirl_plasma(w,h,time,out_rgba)` — WGSL swirl/plasma compute kernel.
- `rr_gpu_draw_tris(w,h,verts,n_verts,indices,n_indices,out_rgba)` — verts stride 7
  `(x,y,z,r,g,b,a)` in pixel coordinates; vertex shader converts to NDC; `Depth32Float`
  z-buffer (`LessEqual`, write), `Rgba8Unorm` target, alpha blending (`src_alpha,
  one_minus_src_alpha`), 256-byte padded row readback.
- `rr_gpu_shutdown()`

On the devbox `/dev/dri` is absent: wgpu selects the Vulkan backend on the Mesa
**llvmpipe (LLVM)** software Vulkan ICD (`deviceType = Cpu`). Real Vulkan command
buffers/SPIR-V shaders execute, but on CPU-emulated Vulkan — timings are NOT physical
GPU throughput and the physical-GPU (L4 >=30 fps) gate cannot be measured here.
PSNR correctness gates are hardware-independent.

## Tests (`test_skia_gpu.py`)

Covers: nested transforms vs analytic matrices, ClipRect/ClipPath intersect/difference,
SaveLayer group alpha, linear/radial/sweep/repeat/mirror gradients, Gaussian blur,
drop shadow, colorMatrix, W3C/Porter-Duff blend modes, winding/evenOdd holes, 20-point
star AA quality, 7 SkSL programs interpreter-vs-VM (<= 1e-4) + 3 512x512 renders,
malformed shader/bytecode/guard-canary tests, GPU vs CPU PSNR >= 48 dB gates for
gradient, blur, swirl plasma and triangles, 1280x720 composite showcase CPU vs GPU
(`p3_showcase_cpu.png`, `p3_showcase_gpu.png`), and native Rattle ELF render from
`to_rscene_at_frame` output. Outputs go to `/tmp/skia_test_out/`.

`test_sksl_functions.py` (also invoked from `test_skia_gpu.py`; standalone runnable)
covers user-defined helper functions: early-return multi-param helpers, helper-calls-
helper chains, nested calls at multiple call sites (slot isolation), `for`/`while`
loops inside helpers, uniform access inside helper bodies, void helpers, forward
references, uniform default initializers (incl. vector broadcast & missing->0),
explicit `iResolution`/`iTime` mapping, static recursion rejection, inline depth
budget, malformed-helper errors, and cross-rendering `/tmp/light_leaks_out/light_leak.sksl`
(read-only) via the C VM at 640x360 (`light_leak_sksl_render.png`, hueShift 0 vs 120).
