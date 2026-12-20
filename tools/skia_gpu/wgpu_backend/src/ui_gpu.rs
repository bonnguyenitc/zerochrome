//! General-Purpose GPU-Native 2D/UI WGSL Compositor (`wgpu` Vulkan)
//!
//! Compiles and caches `ui_compositor.wgsl` into 4 Vulkan compute pipelines:
//!   - `clear_bg`        : Solid / vertical / horizontal / diagonal gradient clear
//!   - `composite_tiled` : 16x16 tile-binned vector/UI/typography/sprite compositor
//!                         (BG, RECT/ROUNDED_RECT, CIRCLE, RING, GLOW, LINE,
//!                          VGLYPH analytic vfont SDF, SPRITE RGBA atlas, STAR)
//!   - `roi_blur`        : ROI-bounded separable Gaussian backdrop blur on `vec4<f32>`
//!   - `pack_rgba8`      : Optional deterministic film grain + RGBA8 pack
//!
//! Entire `.rscene` frames (including Strike B Zero-Chromium TSX compositions with
//! 1,700+ primitives and multiple frosted-glass `BLUR` barriers) execute in ONE
//! Vulkan command encoder submission with persistent GPU device, pipelines, and
//! reusable framebuffer allocations across frames.

use std::sync::{Mutex, OnceLock};

use bytemuck::{Pod, Zeroable};
use wgpu::util::DeviceExt;

use crate::cinema::{
    build_rain_streaks, HexRadarParams, MeshBgParams, OrbBatchParams, OrbSpec, RainHeader,
    SparkleParams, WaveformParams, FX_WGSL, MESH_BG_WGSL, ORB_WGSL, TWO_PI,
};
use crate::{get_gpu, storage_bgl_entry, MAX_PIXELS, MAX_SIGMA};

const UI_COMP_WGSL: &str = include_str!("../shaders/ui_compositor.wgsl");

pub const KIND_BG: u32 = 1;
pub const KIND_RECT: u32 = 2;
pub const KIND_CIRCLE: u32 = 3;
pub const KIND_RING: u32 = 4;
pub const KIND_GLOW: u32 = 5;
pub const KIND_LINE: u32 = 6;
pub const KIND_VGLYPH: u32 = 7;
pub const KIND_SPRITE: u32 = 8;
pub const KIND_BLUR: u32 = 9;
pub const KIND_STAR: u32 = 10;
pub const KIND_FADE: u32 = 11;
pub const KIND_GRAIN: u32 = 12;
pub const KIND_MESH_BG: u32 = 13;
pub const KIND_ORB: u32 = 14;
pub const KIND_HEX_RADAR: u32 = 15;
pub const KIND_WAVEFORM: u32 = 16;
pub const KIND_RAIN: u32 = 17;
pub const KIND_SPARKLE: u32 = 18;

const TILE_SIZE: u32 = 16;

// ---------------------------------------------------------------------------
// C-ABI & GPU Storage Pod Structs (all 16-byte aligned)
// ---------------------------------------------------------------------------

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub struct UiPrim {
    pub p0: [f32; 4],
    pub p1: [f32; 4],
    pub col: [f32; 4],
    pub meta: [u32; 4],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct BgParams {
    dims: [u32; 4], // w, h, mode, 0
    c0: [f32; 4],
    c1: [f32; 4],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct BatchParams {
    dims: [u32; 4],        // w, h, range_offset, 0
    tile_origin: [u32; 4], // tx0, ty0, active_tiles_x, active_tiles_y
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct UiRoiBlurParams {
    dims: [u32; 4], // w, h, dir, radius
    roi: [u32; 4],  // x0, y0, x1, y1
    weights: [f32; 65],
    pad: [f32; 3],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct PackParams {
    dims: [u32; 4],  // w, h, frame_seed, 0
    extra: [f32; 4], // grain_strength, 0, 0, 0
}

// ---------------------------------------------------------------------------
// Cached GPU Engine & Reusable Buffer Pool
// ---------------------------------------------------------------------------

struct UiFrameBuffers {
    w: u32,
    h: u32,
    fb: wgpu::Buffer,
    tmp: wgpu::Buffer,
    packed: wgpu::Buffer,
    staging: wgpu::Buffer,
}

struct DynamicBuf {
    buf: wgpu::Buffer,
    cap_bytes: u64,
}

struct UiEngine {
    bgl_bg: wgpu::BindGroupLayout,
    bgl_comp: wgpu::BindGroupLayout,
    bgl_blur: wgpu::BindGroupLayout,
    bgl_pack: wgpu::BindGroupLayout,
    pl_clear_bg: wgpu::ComputePipeline,
    pl_composite: wgpu::ComputePipeline,
    pl_roi_blur: wgpu::ComputePipeline,
    pl_pack: wgpu::ComputePipeline,
    // Unified Cinema WGSL pipelines sharing the exact same vec4<f32> framebuffer
    pl_mesh_bg: wgpu::ComputePipeline,
    pl_orb: wgpu::ComputePipeline,
    pl_hex_radar: wgpu::ComputePipeline,
    pl_waveform: wgpu::ComputePipeline,
    pl_rain: wgpu::ComputePipeline,
    pl_sparkle: wgpu::ComputePipeline,
    bufs: Option<UiFrameBuffers>,
    prims_buf: Option<DynamicBuf>,
    ranges_buf: Option<DynamicBuf>,
    indices_buf: Option<DynamicBuf>,
    atlas_buf: Option<DynamicBuf>,
}

static UI_ENGINE: OnceLock<Mutex<Option<UiEngine>>> = OnceLock::new();

fn engine_slot() -> &'static Mutex<Option<UiEngine>> {
    UI_ENGINE.get_or_init(|| Mutex::new(None))
}

pub fn clear_ui_cache() {
    if let Ok(mut guard) = engine_slot().lock() {
        *guard = None;
    }
}

fn uniform_bgl_entry(binding: u32) -> wgpu::BindGroupLayoutEntry {
    wgpu::BindGroupLayoutEntry {
        binding,
        visibility: wgpu::ShaderStages::COMPUTE,
        ty: wgpu::BindingType::Buffer {
            ty: wgpu::BufferBindingType::Uniform,
            has_dynamic_offset: false,
            min_binding_size: None,
        },
        count: None,
    }
}

fn make_pipeline(
    device: &wgpu::Device,
    label: &str,
    bgl: &wgpu::BindGroupLayout,
    module: &wgpu::ShaderModule,
    entry: &str,
) -> wgpu::ComputePipeline {
    let pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some(label),
        bind_group_layouts: &[bgl],
        push_constant_ranges: &[],
    });
    device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: Some(label),
        layout: Some(&pl),
        module,
        entry_point: Some(entry),
        compilation_options: Default::default(),
        cache: None,
    })
}

fn build_engine(device: &wgpu::Device) -> UiEngine {
    let shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("ui_compositor.wgsl"),
        source: wgpu::ShaderSource::Wgsl(UI_COMP_WGSL.into()),
    });
    let mod_mesh = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("cinema_mesh_bg.wgsl"),
        source: wgpu::ShaderSource::Wgsl(MESH_BG_WGSL.into()),
    });
    let mod_orb = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("cinema_orb.wgsl"),
        source: wgpu::ShaderSource::Wgsl(ORB_WGSL.into()),
    });
    let mod_fx = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("cinema_fx.wgsl"),
        source: wgpu::ShaderSource::Wgsl(FX_WGSL.into()),
    });

    let bgl_bg = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("ui_bgl_bg"),
        entries: &[uniform_bgl_entry(0), storage_bgl_entry(1, false)],
    });

    let bgl_comp = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("ui_bgl_comp"),
        entries: &[
            uniform_bgl_entry(0),
            storage_bgl_entry(1, true),
            storage_bgl_entry(2, true),
            storage_bgl_entry(3, true),
            storage_bgl_entry(4, true),
            storage_bgl_entry(5, false),
        ],
    });

    let bgl_blur = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("ui_bgl_blur"),
        entries: &[
            storage_bgl_entry(0, true),
            storage_bgl_entry(1, true),
            storage_bgl_entry(2, false),
        ],
    });

    // Note: bgl_pack is (uniform 0, storage read 1, storage read_write 2), reused by cinema rain too.
    let bgl_pack = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("ui_bgl_pack"),
        entries: &[
            uniform_bgl_entry(0),
            storage_bgl_entry(1, true),
            storage_bgl_entry(2, false),
        ],
    });

    UiEngine {
        pl_clear_bg: make_pipeline(device, "ui_pl_clear_bg", &bgl_bg, &shader, "clear_bg"),
        pl_composite: make_pipeline(device, "ui_pl_composite", &bgl_comp, &shader, "composite_tiled"),
        pl_roi_blur: make_pipeline(device, "ui_pl_roi_blur", &bgl_blur, &shader, "roi_blur"),
        pl_pack: make_pipeline(device, "ui_pl_pack", &bgl_pack, &shader, "pack_rgba8"),
        pl_mesh_bg: make_pipeline(device, "ui_pl_mesh_bg", &bgl_bg, &mod_mesh, "main"),
        pl_orb: make_pipeline(device, "ui_pl_orb", &bgl_bg, &mod_orb, "main"),
        pl_hex_radar: make_pipeline(device, "ui_pl_hex_radar", &bgl_bg, &mod_fx, "hex_radar"),
        pl_waveform: make_pipeline(device, "ui_pl_waveform", &bgl_bg, &mod_fx, "waveform"),
        pl_rain: make_pipeline(device, "ui_pl_rain", &bgl_pack, &mod_fx, "rain"),
        pl_sparkle: make_pipeline(device, "ui_pl_sparkle", &bgl_bg, &mod_fx, "sparkle"),
        bgl_bg,
        bgl_comp,
        bgl_blur,
        bgl_pack,
        bufs: None,
        prims_buf: None,
        ranges_buf: None,
        indices_buf: None,
        atlas_buf: None,
    }
}

fn ensure_dynamic_storage<'a>(
    slot: &'a mut Option<DynamicBuf>,
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    label: &str,
    data: &[u8],
) -> &'a wgpu::Buffer {
    let min_bytes = (data.len().max(16) as u64 + 15) & !15;
    let need_alloc = match slot {
        Some(db) => db.cap_bytes < min_bytes,
        None => true,
    };
    if need_alloc {
        let cap = min_bytes.next_power_of_two().max(256);
        let buf = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some(label),
            size: cap,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        *slot = Some(DynamicBuf { buf, cap_bytes: cap });
    }
    let db = slot.as_ref().unwrap();
    if !data.is_empty() {
        queue.write_buffer(&db.buf, 0, data);
    }
    &db.buf
}

impl UiEngine {
    fn ensure_frame_bufs(&mut self, device: &wgpu::Device, w: u32, h: u32) {
        let need = match &self.bufs {
            Some(b) => b.w != w || b.h != h,
            None => true,
        };
        if need {
            let n = (w as u64) * (h as u64);
            let f4_bytes = n * 16;
            let u32_bytes = n * 4;
            let mk_f4 = |label| {
                device.create_buffer(&wgpu::BufferDescriptor {
                    label: Some(label),
                    size: f4_bytes,
                    usage: wgpu::BufferUsages::STORAGE
                        | wgpu::BufferUsages::COPY_SRC
                        | wgpu::BufferUsages::COPY_DST,
                    mapped_at_creation: false,
                })
            };
            let fb = mk_f4("ui_fb");
            let tmp = mk_f4("ui_tmp");
            let packed = device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("ui_packed"),
                size: u32_bytes,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                mapped_at_creation: false,
            });
            let staging = device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("ui_staging"),
                size: u32_bytes,
                usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
                mapped_at_creation: false,
            });
            self.bufs = Some(UiFrameBuffers {
                w,
                h,
                fb,
                tmp,
                packed,
                staging,
            });
        }
    }
}

// ---------------------------------------------------------------------------
// Spatial 16x16 Tile-Binning & Blur-Barrier Splitting
// ---------------------------------------------------------------------------

fn prim_aabb(pr: &UiPrim, w: u32, h: u32) -> Option<(u32, u32, u32, u32)> {
    let kind = pr.meta[0] & 0xFFFF;
    let wf = w as f32;
    let hf = h as f32;
    let (x0, y0, x1, y1): (f32, f32, f32, f32) = match kind {
        KIND_BG | KIND_FADE => (0.0, 0.0, wf, hf),
        KIND_RECT => (
            pr.p0[0] - 1.0,
            pr.p0[1] - 1.0,
            pr.p0[0] + pr.p0[2] + 1.0,
            pr.p0[1] + pr.p0[3] + 1.0,
        ),
        KIND_CIRCLE => {
            let r = pr.p0[2] + 2.0;
            (pr.p0[0] - r, pr.p0[1] - r, pr.p0[0] + r, pr.p0[1] + r)
        }
        KIND_RING | KIND_STAR => {
            let r = pr.p0[2] + 2.0;
            (pr.p0[0] - r, pr.p0[1] - r, pr.p0[0] + r, pr.p0[1] + r)
        }
        KIND_GLOW => {
            let r = pr.p0[2] + 1.0;
            (pr.p0[0] - r, pr.p0[1] - r, pr.p0[0] + r, pr.p0[1] + r)
        }
        KIND_LINE => {
            let pad = pr.p1[0].max(1.0) * 0.5 + 2.0;
            (
                pr.p0[0].min(pr.p0[2]) - pad,
                pr.p0[1].min(pr.p0[3]) - pad,
                pr.p0[0].max(pr.p0[2]) + pad,
                pr.p0[1].max(pr.p0[3]) + pad,
            )
        }
        KIND_VGLYPH => (pr.p1[0] - 1.0, pr.p1[1] - 1.0, pr.p1[2] + 1.0, pr.p1[3] + 1.0),
        KIND_SPRITE => {
            let (hx, hy) = if pr.p1[2] > 0.0 && pr.p1[3] > 0.0 {
                (pr.p1[2] + 2.0, pr.p1[3] + 2.0)
            } else {
                let tw = pr.meta[2] as f32;
                let th = pr.meta[3] as f32;
                let sx = if pr.p0[2].abs() > 1e-6 { 1.0 / pr.p0[2].abs() } else { 1.0 };
                let sy = if pr.p0[3].abs() > 1e-6 { 1.0 / pr.p0[3].abs() } else { 1.0 };
                let ca = pr.p1[0].abs();
                let sa = pr.p1[1].abs();
                (
                    0.5 * (tw * sx * ca + th * sy * sa) + 2.0,
                    0.5 * (tw * sx * sa + th * sy * ca) + 2.0,
                )
            };
            (pr.p0[0] - hx, pr.p0[1] - hy, pr.p0[0] + hx, pr.p0[1] + hy)
        }
        _ => return None,
    };

    let ix0 = x0.floor().max(0.0) as u32;
    let iy0 = y0.floor().max(0.0) as u32;
    let ix1 = (x1.ceil().max(0.0) as u32).min(w);
    let iy1 = (y1.ceil().max(0.0) as u32).min(h);
    if ix1 <= ix0 || iy1 <= iy0 {
        return None;
    }
    Some((ix0, iy0, ix1, iy1))
}

enum RenderStep {
    VectorBatch {
        tx0: u32,
        ty0: u32,
        active_tx: u32,
        active_ty: u32,
        range_offset: u32,
    },
    RoiBlur {
        x0: u32,
        y0: u32,
        x1: u32,
        y1: u32,
        sigma: f32,
    },
    CinemaMeshBg {
        preset: u32,
        frame_seed: u32,
        local: f32,
        intensity: f32,
        tint: [f32; 3],
    },
    CinemaOrbs {
        orbs: Vec<OrbSpec>,
    },
    CinemaHexRadar {
        cx: f32,
        cy: f32,
        radius: f32,
        local: f32,
        stroke_scale: f32,
        persp_dist: f32,
    },
    CinemaWaveform {
        mode: u32,
        cx: f32,
        cy: f32,
        wave_w: f32,
        max_h: f32,
        local: f32,
        scale: f32,
    },
    CinemaRain {
        local: i32,
        count: i32,
        slant: i32,
        alpha: u8,
        ref_w: i32,
        ref_h: i32,
        sx: f32,
        sy: f32,
    },
    CinemaSparkle {
        preset: u32,
        local: f32,
        alpha: f32,
        sx: f32,
        sy: f32,
    },
}

fn bin_batch(
    batch_indices: &[u32],
    prims: &[UiPrim],
    w: u32,
    h: u32,
    all_ranges: &mut Vec<[u32; 2]>,
    all_indices: &mut Vec<u32>,
) -> Option<RenderStep> {
    if batch_indices.is_empty() {
        return None;
    }
    let tiles_x = (w + TILE_SIZE - 1) / TILE_SIZE;
    let tiles_y = (h + TILE_SIZE - 1) / TILE_SIZE;

    let mut min_tx = tiles_x;
    let mut min_ty = tiles_y;
    let mut max_tx = 0u32;
    let mut max_ty = 0u32;

    let mut clipped: Vec<(u32, u32, u32, u32, u32)> = Vec::with_capacity(batch_indices.len());
    for &pi in batch_indices {
        if let Some((x0, y0, x1, y1)) = prim_aabb(&prims[pi as usize], w, h) {
            let tx0 = x0 / TILE_SIZE;
            let ty0 = y0 / TILE_SIZE;
            let tx1 = (x1 - 1) / TILE_SIZE + 1;
            let ty1 = (y1 - 1) / TILE_SIZE + 1;
            if tx0 < min_tx { min_tx = tx0; }
            if ty0 < min_ty { min_ty = ty0; }
            if tx1 > max_tx { max_tx = tx1; }
            if ty1 > max_ty { max_ty = ty1; }
            clipped.push((pi, tx0, ty0, tx1, ty1));
        }
    }
    if clipped.is_empty() || max_tx <= min_tx || max_ty <= min_ty {
        return None;
    }

    let active_tx = max_tx - min_tx;
    let active_ty = max_ty - min_ty;
    let n_tiles = (active_tx as usize) * (active_ty as usize);

    // Two-pass counting sort into contiguous per-tile lists (preserving exact painter's order!)
    let mut counts = vec![0u32; n_tiles];
    for &(_pi, tx0, ty0, tx1, ty1) in &clipped {
        for ty in ty0..ty1 {
            let row = ((ty - min_ty) * active_tx) as usize;
            for tx in tx0..tx1 {
                counts[row + (tx - min_tx) as usize] += 1;
            }
        }
    }

    let range_offset = all_ranges.len() as u32;
    let base_idx = all_indices.len() as u32;
    let mut cursors = vec![0u32; n_tiles];
    let mut running = 0u32;
    for t in 0..n_tiles {
        let c = counts[t];
        all_ranges.push([base_idx + running, c]);
        cursors[t] = running;
        running += c;
    }
    let old_len = all_indices.len();
    all_indices.resize(old_len + running as usize, 0);

    for &(pi, tx0, ty0, tx1, ty1) in &clipped {
        for ty in ty0..ty1 {
            let row = ((ty - min_ty) * active_tx) as usize;
            for tx in tx0..tx1 {
                let slot = row + (tx - min_tx) as usize;
                let dst_pos = old_len + cursors[slot] as usize;
                all_indices[dst_pos] = pi;
                cursors[slot] += 1;
            }
        }
    }

    Some(RenderStep::VectorBatch {
        tx0: min_tx,
        ty0: min_ty,
        active_tx,
        active_ty,
        range_offset,
    })
}

fn unpack_rgba_u32(c: u32) -> [f32; 4] {
    [
        (c & 255) as f32 / 255.0,
        ((c >> 8) & 255) as f32 / 255.0,
        ((c >> 16) & 255) as f32 / 255.0,
        ((c >> 24) & 255) as f32 / 255.0,
    ]
}

// ---------------------------------------------------------------------------
// Public API: Validate + Render Full UI Frame on Vulkan Compute
// ---------------------------------------------------------------------------

pub fn validate_ui_shaders() -> Result<String, String> {
    let (device, _queue, info) = get_gpu()?;
    let mut guard = engine_slot()
        .lock()
        .map_err(|_| "ui engine mutex poisoned".to_string())?;
    if guard.is_none() {
        *guard = Some(build_engine(&device));
    }
    let name = info.name.replace('\\', "\\\\").replace('"', "\\\"");
    Ok(format!(
        "{{\"ok\":true,\"backend\":\"Vulkan\",\"device\":\"{}\",\"shader\":\"ui_compositor.wgsl\",\"pipelines\":[\"clear_bg\",\"composite_tiled\",\"roi_blur\",\"pack_rgba8\"],\"cinema_pipelines\":[\"mesh_bg\",\"orb\",\"hex_radar\",\"waveform\",\"rain\",\"sparkle\"],\"tile_size\":{}}}",
        name, TILE_SIZE
    ))
}

fn encode_ui_mesh_bg(
    device: &wgpu::Device,
    enc: &mut wgpu::CommandEncoder,
    engine: &UiEngine,
    fb: &wgpu::Buffer,
    w: u32,
    h: u32,
    preset: u32,
    frame_seed: u32,
    local: f32,
    intensity: f32,
    tint: [f32; 3],
) {
    let p = MeshBgParams {
        dims: [w, h, preset, frame_seed],
        anim: [local, intensity, 0.0, 0.0],
        tint: [tint[0], tint[1], tint[2], 0.0],
    };
    let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("ui_mesh_bg_p"),
        contents: bytemuck::bytes_of(&p),
        usage: wgpu::BufferUsages::UNIFORM,
    });
    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("ui_mesh_bg_bg"),
        layout: &engine.bgl_bg,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: fb.as_entire_binding() },
        ],
    });
    let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
        label: Some("ui_cinema_mesh_bg"),
        timestamp_writes: None,
    });
    cp.set_pipeline(&engine.pl_mesh_bg);
    cp.set_bind_group(0, &bg, &[]);
    cp.dispatch_workgroups((w + 7) / 8, (h + 7) / 8, 1);
}

fn encode_ui_orbs(
    device: &wgpu::Device,
    enc: &mut wgpu::CommandEncoder,
    engine: &UiEngine,
    fb: &wgpu::Buffer,
    w: u32,
    h: u32,
    orbs: &[OrbSpec],
) {
    if orbs.is_empty() {
        return;
    }
    let wg8_x = (w + 7) / 8;
    let wg8_y = (h + 7) / 8;
    for chunk in orbs.chunks(16) {
        let mut arr = [OrbSpec::zeroed(); 16];
        for (i, o) in chunk.iter().enumerate() {
            arr[i] = *o;
        }
        let p = OrbBatchParams {
            dims: [w, h, chunk.len() as u32, 0],
            orbs: arr,
        };
        let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("ui_orb_p"),
            contents: bytemuck::bytes_of(&p),
            usage: wgpu::BufferUsages::UNIFORM,
        });
        let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("ui_orb_bg"),
            layout: &engine.bgl_bg,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: fb.as_entire_binding() },
            ],
        });
        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("ui_cinema_orb"),
            timestamp_writes: None,
        });
        cp.set_pipeline(&engine.pl_orb);
        cp.set_bind_group(0, &bg, &[]);
        cp.dispatch_workgroups(wg8_x, wg8_y, 1);
    }
}

#[allow(clippy::too_many_arguments)]
pub fn render_ui_frame(
    w: u32,
    h: u32,
    bg_mode: u32,
    bg_c0_rgba: u32,
    bg_c1_rgba: u32,
    prims_in: &[UiPrim],
    atlas: &[u32],
) -> Result<Vec<u8>, String> {
    if w == 0 || h == 0 || (w as u64) * (h as u64) > MAX_PIXELS {
        return Err(format!("invalid UI dimensions {w}x{h}"));
    }

    let (device, queue, _info) = get_gpu()?;
    let mut guard = engine_slot()
        .lock()
        .map_err(|_| "ui engine mutex poisoned".to_string())?;
    if guard.is_none() {
        *guard = Some(build_engine(&device));
    }
    let engine = guard.as_mut().unwrap();
    engine.ensure_frame_bufs(&device, w, h);

    // Normalize primitives (convert KIND_FADE -> fullscreen KIND_RECT; extract KIND_GRAIN;
    // split around BLUR barriers and Cinema WGSL passes in exact painter's order)
    let mut normalized_prims: Vec<UiPrim> = Vec::with_capacity(prims_in.len());
    let mut eff_bg_mode = bg_mode;
    let mut eff_bg_c0 = unpack_rgba_u32(bg_c0_rgba);
    let mut eff_bg_c1 = unpack_rgba_u32(bg_c1_rgba);
    let mut initial_mesh_bg: Option<(u32, u32, f32, f32, [f32; 3])> = None;
    let mut grain_strength = 0.0f32;
    let mut grain_seed = 0u32;

    let mut steps: Vec<RenderStep> = Vec::new();
    let mut cur_batch: Vec<u32> = Vec::new();
    let mut pending_orbs: Vec<OrbSpec> = Vec::new();
    let mut all_ranges: Vec<[u32; 2]> = Vec::new();
    let mut all_indices: Vec<u32> = Vec::new();

    for (idx, &raw_pr) in prims_in.iter().enumerate() {
        let kind = raw_pr.meta[0] & 0xFFFF;
        // Hoist an initial opaque BG or MESH_BG directly into Pass 1 to skip a redundant clear_bg
        if idx == 0 && kind == KIND_BG && raw_pr.col[3] >= 0.999 {
            eff_bg_mode = raw_pr.meta[1];
            eff_bg_c0 = raw_pr.col;
            eff_bg_c1 = raw_pr.p1;
            continue;
        }
        if idx == 0 && kind == KIND_MESH_BG {
            initial_mesh_bg = Some((
                raw_pr.meta[1],
                raw_pr.meta[2],
                raw_pr.p0[0],
                raw_pr.p0[1],
                [raw_pr.col[0], raw_pr.col[1], raw_pr.col[2]],
            ));
            continue;
        }
        if kind == KIND_GRAIN {
            grain_strength = raw_pr.p0[0].clamp(0.0, 32.0);
            grain_seed = raw_pr.meta[1];
            continue;
        }
        if kind == KIND_ORB {
            if !cur_batch.is_empty() {
                if let Some(step) = bin_batch(
                    &cur_batch,
                    &normalized_prims,
                    w,
                    h,
                    &mut all_ranges,
                    &mut all_indices,
                ) {
                    steps.push(step);
                }
                cur_batch.clear();
            }
            pending_orbs.push(OrbSpec {
                geom: raw_pr.p0,
                style: raw_pr.p1,
            });
            continue;
        }

        // Flush any accumulated orbs before a non-orb step
        if !pending_orbs.is_empty() {
            steps.push(RenderStep::CinemaOrbs {
                orbs: std::mem::take(&mut pending_orbs),
            });
        }

        if kind == KIND_BLUR
            || kind == KIND_MESH_BG
            || kind == KIND_HEX_RADAR
            || kind == KIND_WAVEFORM
            || kind == KIND_RAIN
            || kind == KIND_SPARKLE
        {
            if !cur_batch.is_empty() {
                if let Some(step) = bin_batch(
                    &cur_batch,
                    &normalized_prims,
                    w,
                    h,
                    &mut all_ranges,
                    &mut all_indices,
                ) {
                    steps.push(step);
                }
                cur_batch.clear();
            }
            match kind {
                KIND_BLUR => {
                    let bx0 = raw_pr.p0[0].floor().max(0.0) as u32;
                    let by0 = raw_pr.p0[1].floor().max(0.0) as u32;
                    let bx1 = ((raw_pr.p0[0] + raw_pr.p0[2]).ceil().max(0.0) as u32).min(w);
                    let by1 = ((raw_pr.p0[1] + raw_pr.p0[3]).ceil().max(0.0) as u32).min(h);
                    let radius_px = raw_pr.p1[0];
                    let sigma_override = raw_pr.p1[1];
                    if bx1 > bx0 && by1 > by0 && (radius_px > 0.0 || sigma_override > 0.0) {
                        let sig = if sigma_override > 0.0 {
                            sigma_override.clamp(0.5, MAX_SIGMA)
                        } else {
                            // Match spatial variance of CPU box blur of radius r: sigma = r / sqrt(3)
                            (radius_px / 1.732_050_8).clamp(0.5, MAX_SIGMA)
                        };
                        steps.push(RenderStep::RoiBlur {
                            x0: bx0,
                            y0: by0,
                            x1: bx1,
                            y1: by1,
                            sigma: sig,
                        });
                    }
                }
                KIND_MESH_BG => {
                    steps.push(RenderStep::CinemaMeshBg {
                        preset: raw_pr.meta[1],
                        frame_seed: raw_pr.meta[2],
                        local: raw_pr.p0[0],
                        intensity: raw_pr.p0[1],
                        tint: [raw_pr.col[0], raw_pr.col[1], raw_pr.col[2]],
                    });
                }
                KIND_HEX_RADAR => {
                    steps.push(RenderStep::CinemaHexRadar {
                        cx: raw_pr.p0[0],
                        cy: raw_pr.p0[1],
                        radius: raw_pr.p0[2],
                        local: raw_pr.p0[3],
                        stroke_scale: raw_pr.p1[0].max(0.25),
                        persp_dist: raw_pr.p1[1].max(100.0),
                    });
                }
                KIND_WAVEFORM => {
                    steps.push(RenderStep::CinemaWaveform {
                        mode: raw_pr.meta[1],
                        cx: raw_pr.p0[0],
                        cy: raw_pr.p0[1],
                        wave_w: raw_pr.p0[2],
                        max_h: raw_pr.p0[3],
                        local: raw_pr.p1[0],
                        scale: raw_pr.p1[1].max(0.25),
                    });
                }
                KIND_RAIN => {
                    steps.push(RenderStep::CinemaRain {
                        local: raw_pr.p0[0].round() as i32,
                        count: raw_pr.meta[1].min(512) as i32,
                        slant: raw_pr.p0[1].round() as i32,
                        alpha: raw_pr.p0[2].clamp(0.0, 255.0).round() as u8,
                        ref_w: raw_pr.p1[0].max(1.0).round() as i32,
                        ref_h: raw_pr.p1[1].max(1.0).round() as i32,
                        sx: raw_pr.p1[2].max(0.01),
                        sy: raw_pr.p1[3].max(0.01),
                    });
                }
                KIND_SPARKLE => {
                    steps.push(RenderStep::CinemaSparkle {
                        preset: raw_pr.meta[1],
                        local: raw_pr.p0[0],
                        alpha: raw_pr.p0[1].clamp(0.0, 1.0),
                        sx: raw_pr.p0[2].max(0.01),
                        sy: raw_pr.p0[3].max(0.01),
                    });
                }
                _ => {}
            }
            continue;
        }
        let mut pr = raw_pr;
        if kind == KIND_FADE {
            pr.p0 = [0.0, 0.0, w as f32, h as f32];
            pr.p1 = [0.0, 0.0, 0.0, 0.0];
            pr.meta[0] = (pr.meta[0] & !0xFFFF) | KIND_RECT;
        }
        let p_idx = normalized_prims.len() as u32;
        normalized_prims.push(pr);
        cur_batch.push(p_idx);
    }

    if !pending_orbs.is_empty() {
        steps.push(RenderStep::CinemaOrbs {
            orbs: std::mem::take(&mut pending_orbs),
        });
    }
    if let Some(step) = bin_batch(
        &cur_batch,
        &normalized_prims,
        w,
        h,
        &mut all_ranges,
        &mut all_indices,
    ) {
        steps.push(step);
    }

    // Upload all frame buffers in one shot BEFORE encoding dispatches
    let prim_bytes: &[u8] = if normalized_prims.is_empty() {
        &[]
    } else {
        bytemuck::cast_slice(&normalized_prims)
    };
    let range_bytes: &[u8] = if all_ranges.is_empty() {
        &[]
    } else {
        bytemuck::cast_slice(&all_ranges)
    };
    let index_bytes: &[u8] = if all_indices.is_empty() {
        &[]
    } else {
        bytemuck::cast_slice(&all_indices)
    };
    let atlas_bytes: &[u8] = if atlas.is_empty() {
        &[]
    } else {
        bytemuck::cast_slice(atlas)
    };

    ensure_dynamic_storage(&mut engine.prims_buf, &device, &queue, "ui_prims", prim_bytes);
    ensure_dynamic_storage(&mut engine.ranges_buf, &device, &queue, "ui_tile_ranges", range_bytes);
    ensure_dynamic_storage(&mut engine.indices_buf, &device, &queue, "ui_tile_indices", index_bytes);
    ensure_dynamic_storage(&mut engine.atlas_buf, &device, &queue, "ui_atlas", atlas_bytes);

    let bufs = engine.bufs.as_ref().unwrap();
    let prims_buf = &engine.prims_buf.as_ref().unwrap().buf;
    let ranges_buf = &engine.ranges_buf.as_ref().unwrap().buf;
    let indices_buf = &engine.indices_buf.as_ref().unwrap().buf;
    let atlas_buf = &engine.atlas_buf.as_ref().unwrap().buf;

    let wg16_x = (w + 15) / 16;
    let wg16_y = (h + 15) / 16;
    let wg8_x = (w + 7) / 8;
    let wg8_y = (h + 7) / 8;

    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor {
        label: Some("ui_frame_enc"),
    });

    // Pass 1: Clear / Gradient Background OR hoisted initial Cinema MESH_BG
    if let Some((preset, frame_seed, local, intensity, tint)) = initial_mesh_bg {
        encode_ui_mesh_bg(
            &device,
            &mut enc,
            engine,
            &bufs.fb,
            w,
            h,
            preset,
            frame_seed,
            local,
            intensity,
            tint,
        );
    } else {
        let bg_params = BgParams {
            dims: [w, h, eff_bg_mode, 0],
            c0: eff_bg_c0,
            c1: eff_bg_c1,
        };
        let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("ui_bg_p"),
            contents: bytemuck::bytes_of(&bg_params),
            usage: wgpu::BufferUsages::UNIFORM,
        });
        let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("ui_bg_bg"),
            layout: &engine.bgl_bg,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
            ],
        });
        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("ui_clear_bg"),
            timestamp_writes: None,
        });
        cp.set_pipeline(&engine.pl_clear_bg);
        cp.set_bind_group(0, &bg, &[]);
        cp.dispatch_workgroups(wg16_x, wg16_y, 1);
    }

    // Pass 2..K: Ordered vector batches, ROI BLUR barriers, and Cinema WGSL passes
    for step in steps {
        match step {
            RenderStep::VectorBatch {
                tx0,
                ty0,
                active_tx,
                active_ty,
                range_offset,
            } => {
                let bp = BatchParams {
                    dims: [w, h, range_offset, 0],
                    tile_origin: [tx0, ty0, active_tx, active_ty],
                };
                let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("ui_batch_p"),
                    contents: bytemuck::bytes_of(&bp),
                    usage: wgpu::BufferUsages::UNIFORM,
                });
                let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("ui_comp_bg"),
                    layout: &engine.bgl_comp,
                    entries: &[
                        wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 1, resource: prims_buf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 2, resource: ranges_buf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 3, resource: indices_buf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 4, resource: atlas_buf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 5, resource: bufs.fb.as_entire_binding() },
                    ],
                });
                let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                    label: Some("ui_composite_tiled"),
                    timestamp_writes: None,
                });
                cp.set_pipeline(&engine.pl_composite);
                cp.set_bind_group(0, &bg, &[]);
                cp.dispatch_workgroups(active_tx, active_ty, 1);
            }
            RenderStep::RoiBlur { x0, y0, x1, y1, sigma } => {
                let rw = x1 - x0;
                let rh = y1 - y0;
                let stride: u32 = if sigma >= 4.0 { 2 } else { 1 };
                let rad = (((sigma * 2.25) / (stride as f32)).ceil() as i32).clamp(1, 24) as u32;
                let mut weights = [0.0f32; 65];
                let sd = sigma as f64;
                let inv2s2 = 1.0f64 / (2.0 * sd * sd);
                let mut sum = 0.0f64;
                for i in -(rad as i32)..=(rad as i32) {
                    let d = (i as f64) * (stride as f64);
                    let v = (-d * d * inv2s2).exp();
                    weights[(i + rad as i32) as usize] = v as f32;
                    sum += v;
                }
                if sum <= 0.0 { sum = 1.0; }
                for i in 0..(2 * rad as usize + 1) {
                    weights[i] = (weights[i] as f64 / sum) as f32;
                }
                let rad_packed = rad | (stride << 16);
                let ph = UiRoiBlurParams {
                    dims: [w, h, 0, rad_packed],
                    roi: [x0, y0, x1, y1],
                    weights,
                    pad: [0.0; 3],
                };
                let pv = UiRoiBlurParams {
                    dims: [w, h, 1, rad_packed],
                    roi: [x0, y0, x1, y1],
                    weights,
                    pad: [0.0; 3],
                };
                let ph_buf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("ui_blur_h_p"),
                    contents: bytemuck::bytes_of(&ph),
                    usage: wgpu::BufferUsages::STORAGE,
                });
                let pv_buf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("ui_blur_v_p"),
                    contents: bytemuck::bytes_of(&pv),
                    usage: wgpu::BufferUsages::STORAGE,
                });
                let bg_h = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("ui_blur_bg_h"),
                    layout: &engine.bgl_blur,
                    entries: &[
                        wgpu::BindGroupEntry { binding: 0, resource: ph_buf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 2, resource: bufs.tmp.as_entire_binding() },
                    ],
                });
                let bg_v = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("ui_blur_bg_v"),
                    layout: &engine.bgl_blur,
                    entries: &[
                        wgpu::BindGroupEntry { binding: 0, resource: pv_buf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 1, resource: bufs.tmp.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 2, resource: bufs.fb.as_entire_binding() },
                    ],
                });
                let bwg_x = (rw + 15) / 16;
                let bwg_y = (rh + 15) / 16;
                let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                    label: Some("ui_roi_blur"),
                    timestamp_writes: None,
                });
                cp.set_pipeline(&engine.pl_roi_blur);
                cp.set_bind_group(0, &bg_h, &[]);
                cp.dispatch_workgroups(bwg_x, bwg_y, 1);
                cp.set_bind_group(0, &bg_v, &[]);
                cp.dispatch_workgroups(bwg_x, bwg_y, 1);
            }
            RenderStep::CinemaMeshBg {
                preset,
                frame_seed,
                local,
                intensity,
                tint,
            } => {
                encode_ui_mesh_bg(
                    &device,
                    &mut enc,
                    engine,
                    &bufs.fb,
                    w,
                    h,
                    preset,
                    frame_seed,
                    local,
                    intensity,
                    tint,
                );
            }
            RenderStep::CinemaOrbs { orbs } => {
                encode_ui_orbs(&device, &mut enc, engine, &bufs.fb, w, h, &orbs);
            }
            RenderStep::CinemaHexRadar {
                cx,
                cy,
                radius,
                local,
                stroke_scale,
                persp_dist,
            } => {
                let p = HexRadarParams {
                    dims: [w, h, 0, 0],
                    geom: [cx, cy, radius, local],
                    extra: [stroke_scale, persp_dist, 0.0, 0.0],
                };
                let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("ui_hex_radar_p"),
                    contents: bytemuck::bytes_of(&p),
                    usage: wgpu::BufferUsages::UNIFORM,
                });
                let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("ui_hex_radar_bg"),
                    layout: &engine.bgl_bg,
                    entries: &[
                        wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
                    ],
                });
                let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                    label: Some("ui_cinema_hex_radar"),
                    timestamp_writes: None,
                });
                cp.set_pipeline(&engine.pl_hex_radar);
                cp.set_bind_group(0, &bg, &[]);
                cp.dispatch_workgroups(wg8_x, wg8_y, 1);
                drop(cp);

                // Match cinema_fx.rt: center royal amethyst pinwheel orb
                let orb_r = (radius / 5.0).max(16.0 * stroke_scale);
                let center_orb = OrbSpec {
                    geom: [cx, cy, orb_r, local * 2400.0 * (TWO_PI / 65536.0)],
                    style: [3.0, 250.0 / 255.0, 0.0, 0.0],
                };
                encode_ui_orbs(&device, &mut enc, engine, &bufs.fb, w, h, &[center_orb]);
            }
            RenderStep::CinemaWaveform {
                mode,
                cx,
                cy,
                wave_w,
                max_h,
                local,
                scale,
            } => {
                let p = WaveformParams {
                    dims: [w, h, mode, 0],
                    geom: [cx, cy, wave_w, max_h],
                    anim: [local, scale, 0.0, 0.0],
                };
                let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("ui_waveform_p"),
                    contents: bytemuck::bytes_of(&p),
                    usage: wgpu::BufferUsages::UNIFORM,
                });
                let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("ui_waveform_bg"),
                    layout: &engine.bgl_bg,
                    entries: &[
                        wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
                    ],
                });
                let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                    label: Some("ui_cinema_waveform"),
                    timestamp_writes: None,
                });
                cp.set_pipeline(&engine.pl_waveform);
                cp.set_bind_group(0, &bg, &[]);
                cp.dispatch_workgroups(wg8_x, wg8_y, 1);
            }
            RenderStep::CinemaRain {
                local,
                count,
                slant,
                alpha,
                ref_w,
                ref_h,
                sx,
                sy,
            } => {
                let streaks = build_rain_streaks(ref_w, ref_h, sx, sy, local, count, slant, alpha);
                if !streaks.is_empty() {
                    let sc = 0.5 * (sx + sy);
                    let hdr = RainHeader {
                        dims: [w, h, streaks.len() as u32, 0],
                        style: [sc, 0.0, 0.0, 0.0],
                    };
                    let hbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("ui_rain_hdr"),
                        contents: bytemuck::bytes_of(&hdr),
                        usage: wgpu::BufferUsages::UNIFORM,
                    });
                    let sbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("ui_rain_streaks"),
                        contents: bytemuck::cast_slice(&streaks),
                        usage: wgpu::BufferUsages::STORAGE,
                    });
                    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                        label: Some("ui_rain_bg"),
                        layout: &engine.bgl_pack,
                        entries: &[
                            wgpu::BindGroupEntry { binding: 0, resource: hbuf.as_entire_binding() },
                            wgpu::BindGroupEntry { binding: 1, resource: sbuf.as_entire_binding() },
                            wgpu::BindGroupEntry { binding: 2, resource: bufs.fb.as_entire_binding() },
                        ],
                    });
                    let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                        label: Some("ui_cinema_rain"),
                        timestamp_writes: None,
                    });
                    cp.set_pipeline(&engine.pl_rain);
                    cp.set_bind_group(0, &bg, &[]);
                    cp.dispatch_workgroups(wg8_x, wg8_y, 1);
                }
            }
            RenderStep::CinemaSparkle {
                preset,
                local,
                alpha,
                sx,
                sy,
            } => {
                let p = SparkleParams {
                    dims: [w, h, preset, 0],
                    anim: [local, alpha, sx, sy],
                };
                let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("ui_sparkle_p"),
                    contents: bytemuck::bytes_of(&p),
                    usage: wgpu::BufferUsages::UNIFORM,
                });
                let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("ui_sparkle_bg"),
                    layout: &engine.bgl_bg,
                    entries: &[
                        wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
                    ],
                });
                let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                    label: Some("ui_cinema_sparkle"),
                    timestamp_writes: None,
                });
                cp.set_pipeline(&engine.pl_sparkle);
                cp.set_bind_group(0, &bg, &[]);
                cp.dispatch_workgroups(wg8_x, wg8_y, 1);
            }
        }
    }

    // Final pass: Optional deterministic grain + RGBA8 pack
    {
        let pp = PackParams {
            dims: [w, h, grain_seed, 0],
            extra: [grain_strength, 0.0, 0.0, 0.0],
        };
        let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("ui_pack_p"),
            contents: bytemuck::bytes_of(&pp),
            usage: wgpu::BufferUsages::UNIFORM,
        });
        let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("ui_pack_bg"),
            layout: &engine.bgl_pack,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 2, resource: bufs.packed.as_entire_binding() },
            ],
        });
        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("ui_pack_pass"),
            timestamp_writes: None,
        });
        cp.set_pipeline(&engine.pl_pack);
        cp.set_bind_group(0, &bg, &[]);
        cp.dispatch_workgroups(wg16_x, wg16_y, 1);
    }

    let out_bytes = (w as usize) * (h as usize) * 4;
    enc.copy_buffer_to_buffer(&bufs.packed, 0, &bufs.staging, 0, out_bytes as u64);
    queue.submit(Some(enc.finish()));

    let slice = bufs.staging.slice(..);
    let (tx, rx) = std::sync::mpsc::channel();
    slice.map_async(wgpu::MapMode::Read, move |r| {
        let _ = tx.send(r);
    });
    let _ = device.poll(wgpu::Maintain::Wait);
    match rx.recv() {
        Ok(Ok(())) => {}
        _ => return Err("ui staging readback failed".to_string()),
    }
    let data = slice.get_mapped_range().to_vec();
    bufs.staging.unmap();
    Ok(data)
}
