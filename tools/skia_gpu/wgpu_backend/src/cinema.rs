//! GPU-Native ElevenLabs v3 Cinema WGSL Pipeline (`wgpu` Vulkan)
//!
//! Compiles and caches real WGSL compute pipelines:
//!   - `cinema_mesh_bg.wgsl` : ElevenLabs v3 atmospheric mesh gradients + optional film grain
//!   - `cinema_orb.wgsl`     : Analytic glossy pleated & feathered iridescent pearl voice orbs
//!   - `cinema_fx.wgsl`      : ROI separable Gaussian blur, analytic SDF frosted glass card,
//!                             3D perspective HEX_RADAR, WAVEFORM pill bars, diagonal RAIN streaks,
//!                             4-point SPARKLE flares / wireframe arcs, frosted V3 emblem, & RGBA8 pack
//!
//! All passes execute in a single Vulkan command encoder on GPU-resident `vec4<f32>` buffers,
//! with cached pipelines and reusable framebuffer allocations across animation frames.

use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};

use bytemuck::{Pod, Zeroable};
use wgpu::util::DeviceExt;

use crate::{blur_weights, get_gpu, storage_bgl_entry, MAX_PIXELS, MAX_SIGMA};

pub(crate) const MESH_BG_WGSL: &str = include_str!("../shaders/cinema_mesh_bg.wgsl");
pub(crate) const ORB_WGSL: &str = include_str!("../shaders/cinema_orb.wgsl");
pub(crate) const FX_WGSL: &str = include_str!("../shaders/cinema_fx.wgsl");

pub(crate) const TWO_PI: f32 = std::f32::consts::TAU;
const DEG_TO_RAD: f32 = std::f32::consts::PI / 180.0;

// ---------------------------------------------------------------------------
// Uniform / Storage Pod structs (all 16-byte aligned to match WGSL)
// ---------------------------------------------------------------------------

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub(crate) struct MeshBgParams {
    pub(crate) dims: [u32; 4], // w, h, preset, frame_seed
    pub(crate) anim: [f32; 4], // local, intensity, grain_strength, 0
    pub(crate) tint: [f32; 4], // r, g, b, 0
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub(crate) struct OrbSpec {
    pub(crate) geom: [f32; 4],  // cx, cy, radius, rot_rad
    pub(crate) style: [f32; 4], // palette, alpha, soft_edge, 0
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub(crate) struct OrbBatchParams {
    pub(crate) dims: [u32; 4], // w, h, count, 0
    pub(crate) orbs: [OrbSpec; 16],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct RoiBlurParams {
    dims: [u32; 4], // w, h, dir, radius
    roi: [u32; 4],  // x0, y0, x1, y1
    weights: [f32; 65],
    pad: [f32; 3],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct GlassCardParams {
    dims: [u32; 4],  // w, h, ui_style, 0
    rect: [f32; 4],  // cx, cy, half_w, half_h
    style: [f32; 4], // corner_rad, rim_alpha, shadow_alpha, scale
    tint: [f32; 4],  // r, g, b, a
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub(crate) struct HexRadarParams {
    pub(crate) dims: [u32; 4],  // w, h, 0, 0
    pub(crate) geom: [f32; 4],  // cx, cy, radius, local
    pub(crate) extra: [f32; 4], // stroke_scale, persp_dist, 0, 0
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub(crate) struct WaveformParams {
    pub(crate) dims: [u32; 4], // w, h, mode, 0
    pub(crate) geom: [f32; 4], // cx, cy, wave_w, max_h
    pub(crate) anim: [f32; 4], // local, scale, 0, 0
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub(crate) struct RainHeader {
    pub(crate) dims: [u32; 4],  // w, h, count, 0
    pub(crate) style: [f32; 4], // scale, 0, 0, 0
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub(crate) struct RainStreak {
    pub(crate) seg: [f32; 4],  // x0, y0, x1, y1
    pub(crate) col: [f32; 4],  // r, g, b, a
    pub(crate) meta: [f32; 4], // thick, min_x, max_x, 0
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub(crate) struct SparkleParams {
    pub(crate) dims: [u32; 4], // w, h, preset, 0
    pub(crate) anim: [f32; 4], // local, alpha, scale_x, scale_y
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct V3EmblemParams {
    dims: [u32; 4], // w, h, 0, 0
    geom: [f32; 4], // cx, cy, scale, alpha
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct PostPackParams {
    dims: [u32; 4],  // w, h, frame_seed, 0
    fade: [f32; 4],  // r, g, b, a
    extra: [f32; 4], // grain_strength, 0, 0, 0
}

// ---------------------------------------------------------------------------
// Cached GPU Engine & Framebuffer Pool
// ---------------------------------------------------------------------------

struct FrameBuffers {
    w: u32,
    h: u32,
    fb: wgpu::Buffer,
    tmp: wgpu::Buffer,
    blur: wgpu::Buffer,
    packed: wgpu::Buffer,
    staging: wgpu::Buffer,
}

struct CinemaEngine {
    bgl_u_rw: wgpu::BindGroupLayout,
    bgl_u_r_rw: wgpu::BindGroupLayout,
    bgl_r_r_rw: wgpu::BindGroupLayout,
    pl_mesh_bg: wgpu::ComputePipeline,
    pl_orb: wgpu::ComputePipeline,
    pl_roi_blur: wgpu::ComputePipeline,
    pl_glass_card: wgpu::ComputePipeline,
    pl_hex_radar: wgpu::ComputePipeline,
    pl_waveform: wgpu::ComputePipeline,
    pl_rain: wgpu::ComputePipeline,
    pl_sparkle: wgpu::ComputePipeline,
    pl_v3_emblem: wgpu::ComputePipeline,
    pl_post_pack: wgpu::ComputePipeline,
    bufs: Option<FrameBuffers>,
}

static CINEMA_ENGINE: OnceLock<Mutex<Option<CinemaEngine>>> = OnceLock::new();

fn engine_slot() -> &'static Mutex<Option<CinemaEngine>> {
    CINEMA_ENGINE.get_or_init(|| Mutex::new(None))
}

pub fn clear_cinema_cache() {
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

fn make_compute_pipeline(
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

fn build_engine(device: &wgpu::Device) -> CinemaEngine {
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

    let bgl_u_rw = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("cinema_bgl_u_rw"),
        entries: &[uniform_bgl_entry(0), storage_bgl_entry(1, false)],
    });
    let bgl_u_r_rw = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("cinema_bgl_u_r_rw"),
        entries: &[
            uniform_bgl_entry(0),
            storage_bgl_entry(1, true),
            storage_bgl_entry(2, false),
        ],
    });
    let bgl_r_r_rw = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("cinema_bgl_r_r_rw"),
        entries: &[
            storage_bgl_entry(0, true),
            storage_bgl_entry(1, true),
            storage_bgl_entry(2, false),
        ],
    });

    CinemaEngine {
        pl_mesh_bg: make_compute_pipeline(device, "pl_mesh_bg", &bgl_u_rw, &mod_mesh, "main"),
        pl_orb: make_compute_pipeline(device, "pl_orb", &bgl_u_rw, &mod_orb, "main"),
        pl_roi_blur: make_compute_pipeline(device, "pl_roi_blur", &bgl_r_r_rw, &mod_fx, "roi_blur"),
        pl_glass_card: make_compute_pipeline(
            device,
            "pl_glass_card",
            &bgl_u_r_rw,
            &mod_fx,
            "frosted_glass_card",
        ),
        pl_hex_radar: make_compute_pipeline(device, "pl_hex_radar", &bgl_u_rw, &mod_fx, "hex_radar"),
        pl_waveform: make_compute_pipeline(device, "pl_waveform", &bgl_u_rw, &mod_fx, "waveform"),
        pl_rain: make_compute_pipeline(device, "pl_rain", &bgl_u_r_rw, &mod_fx, "rain"),
        pl_sparkle: make_compute_pipeline(device, "pl_sparkle", &bgl_u_rw, &mod_fx, "sparkle"),
        pl_v3_emblem: make_compute_pipeline(
            device,
            "pl_v3_emblem",
            &bgl_u_r_rw,
            &mod_fx,
            "v3_glass_emblem",
        ),
        pl_post_pack: make_compute_pipeline(
            device,
            "pl_post_pack",
            &bgl_u_r_rw,
            &mod_fx,
            "post_pack",
        ),
        bgl_u_rw,
        bgl_u_r_rw,
        bgl_r_r_rw,
        bufs: None,
    }
}

impl CinemaEngine {
    fn ensure_bufs(&mut self, device: &wgpu::Device, w: u32, h: u32) -> &FrameBuffers {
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
            let fb = mk_f4("cinema_fb");
            let tmp = mk_f4("cinema_tmp");
            let blur = mk_f4("cinema_blur");
            let packed = device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("cinema_packed"),
                size: u32_bytes,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                mapped_at_creation: false,
            });
            let staging = device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("cinema_staging"),
                size: u32_bytes,
                usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
                mapped_at_creation: false,
            });
            self.bufs = Some(FrameBuffers {
                w,
                h,
                fb,
                tmp,
                blur,
                packed,
                staging,
            });
        }
        self.bufs.as_ref().unwrap()
    }
}

// ---------------------------------------------------------------------------
// Tiny zero-dependency JSON parser (supports Cinema Frame Descriptor)
// ---------------------------------------------------------------------------

#[allow(dead_code)]
#[derive(Debug, Clone)]
enum JsonVal {
    Null,
    Bool(bool),
    Num(f64),
    Str(String),
    Arr(Vec<JsonVal>),
    Obj(HashMap<String, JsonVal>),
}

impl JsonVal {
    fn as_obj(&self) -> Option<&HashMap<String, JsonVal>> {
        if let JsonVal::Obj(m) = self { Some(m) } else { None }
    }
    fn as_arr(&self) -> Option<&[JsonVal]> {
        if let JsonVal::Arr(v) = self { Some(v) } else { None }
    }
    fn as_str(&self) -> Option<&str> {
        if let JsonVal::Str(s) = self { Some(s) } else { None }
    }
    fn as_f64(&self) -> Option<f64> {
        if let JsonVal::Num(n) = self { Some(*n) } else { None }
    }
}

struct JsonParser<'a> {
    b: &'a [u8],
    i: usize,
}

impl<'a> JsonParser<'a> {
    fn skip_ws(&mut self) {
        while self.i < self.b.len() {
            match self.b[self.i] {
                b' ' | b'\t' | b'\r' | b'\n' => self.i += 1,
                _ => break,
            }
        }
    }
    fn peek(&mut self) -> Option<u8> {
        self.skip_ws();
        self.b.get(self.i).copied()
    }
    fn parse_val(&mut self) -> Result<JsonVal, String> {
        match self.peek() {
            Some(b'{') => self.parse_obj(),
            Some(b'[') => self.parse_arr(),
            Some(b'"') => self.parse_str().map(JsonVal::Str),
            Some(b't') => {
                if self.b[self.i..].starts_with(b"true") {
                    self.i += 4;
                    Ok(JsonVal::Bool(true))
                } else {
                    Err("invalid token".into())
                }
            }
            Some(b'f') => {
                if self.b[self.i..].starts_with(b"false") {
                    self.i += 5;
                    Ok(JsonVal::Bool(false))
                } else {
                    Err("invalid token".into())
                }
            }
            Some(b'n') => {
                if self.b[self.i..].starts_with(b"null") {
                    self.i += 4;
                    Ok(JsonVal::Null)
                } else {
                    Err("invalid token".into())
                }
            }
            Some(c) if c == b'-' || c.is_ascii_digit() => self.parse_num(),
            _ => Err(format!("unexpected byte at {}", self.i)),
        }
    }
    fn parse_str(&mut self) -> Result<String, String> {
        self.skip_ws();
        if self.b.get(self.i) != Some(&b'"') {
            return Err("expected '\"'".into());
        }
        self.i += 1;
        let mut s = String::new();
        while self.i < self.b.len() {
            let c = self.b[self.i];
            self.i += 1;
            if c == b'"' {
                return Ok(s);
            }
            if c == b'\\' {
                if self.i >= self.b.len() {
                    return Err("unterminated escape".into());
                }
                let e = self.b[self.i];
                self.i += 1;
                match e {
                    b'"' => s.push('"'),
                    b'\\' => s.push('\\'),
                    b'/' => s.push('/'),
                    b'n' => s.push('\n'),
                    b'r' => s.push('\r'),
                    b't' => s.push('\t'),
                    other => s.push(other as char),
                }
            } else {
                s.push(c as char);
            }
        }
        Err("unterminated string".into())
    }
    fn parse_num(&mut self) -> Result<JsonVal, String> {
        self.skip_ws();
        let start = self.i;
        if self.b.get(self.i) == Some(&b'-') {
            self.i += 1;
        }
        while self.i < self.b.len() {
            let c = self.b[self.i];
            if c.is_ascii_digit() || matches!(c, b'.' | b'e' | b'E' | b'+' | b'-') {
                self.i += 1;
            } else {
                break;
            }
        }
        let slice = std::str::from_utf8(&self.b[start..self.i]).map_err(|_| "bad utf8")?;
        slice
            .parse::<f64>()
            .map(JsonVal::Num)
            .map_err(|_| format!("invalid number '{slice}'"))
    }
    fn parse_arr(&mut self) -> Result<JsonVal, String> {
        self.i += 1; // '['
        let mut out = Vec::new();
        if self.peek() == Some(b']') {
            self.i += 1;
            return Ok(JsonVal::Arr(out));
        }
        loop {
            out.push(self.parse_val()?);
            match self.peek() {
                Some(b',') => self.i += 1,
                Some(b']') => {
                    self.i += 1;
                    return Ok(JsonVal::Arr(out));
                }
                _ => return Err("expected ',' or ']'".into()),
            }
        }
    }
    fn parse_obj(&mut self) -> Result<JsonVal, String> {
        self.i += 1; // '{'
        let mut out = HashMap::new();
        if self.peek() == Some(b'}') {
            self.i += 1;
            return Ok(JsonVal::Obj(out));
        }
        loop {
            let k = self.parse_str()?;
            if self.peek() != Some(b':') {
                return Err("expected ':'".into());
            }
            self.i += 1;
            let v = self.parse_val()?;
            out.insert(k, v);
            match self.peek() {
                Some(b',') => self.i += 1,
                Some(b'}') => {
                    self.i += 1;
                    return Ok(JsonVal::Obj(out));
                }
                _ => return Err("expected ',' or '}'".into()),
            }
        }
    }
}

fn parse_json(src: &str) -> Result<JsonVal, String> {
    let mut p = JsonParser { b: src.as_bytes(), i: 0 };
    p.parse_val()
}

fn get_f32(m: &HashMap<String, JsonVal>, key: &str, default: f32) -> f32 {
    m.get(key).and_then(|v| v.as_f64()).map(|n| n as f32).unwrap_or(default)
}

fn get_u32(m: &HashMap<String, JsonVal>, key: &str, default: u32) -> u32 {
    m.get(key)
        .and_then(|v| v.as_f64())
        .map(|n| n.max(0.0) as u32)
        .unwrap_or(default)
}

fn get_rgb(m: &HashMap<String, JsonVal>, key: &str, default: [f32; 3]) -> [f32; 3] {
    if let Some(arr) = m.get(key).and_then(|v| v.as_arr()) {
        if arr.len() >= 3 {
            let r = arr[0].as_f64().unwrap_or(0.0) as f32;
            let g = arr[1].as_f64().unwrap_or(0.0) as f32;
            let b = arr[2].as_f64().unwrap_or(0.0) as f32;
            return [r / 255.0, g / 255.0, b / 255.0];
        }
    }
    default
}

fn get_rgba(m: &HashMap<String, JsonVal>, key: &str, default: [f32; 4]) -> [f32; 4] {
    if let Some(arr) = m.get(key).and_then(|v| v.as_arr()) {
        if arr.len() >= 4 {
            let r = arr[0].as_f64().unwrap_or(0.0) as f32;
            let g = arr[1].as_f64().unwrap_or(0.0) as f32;
            let b = arr[2].as_f64().unwrap_or(0.0) as f32;
            let a = arr[3].as_f64().unwrap_or(0.0) as f32;
            return [r / 255.0, g / 255.0, b / 255.0, a / 255.0];
        }
    }
    default
}

// Exact deterministic PRNG matching crates/remotion_core/src/random.rt
fn random_u32(seed: u32) -> u32 {
    let mut z = seed.wrapping_add(0x9E37_79B9);
    z = (z ^ (z >> 16)).wrapping_mul(0x85EB_CA6B);
    z = (z ^ (z >> 13)).wrapping_mul(0xC2B2_AE35);
    z ^ (z >> 16)
}

pub(crate) fn build_rain_streaks(
    ref_w: i32,
    ref_h: i32,
    sx: f32,
    sy: f32,
    local: i32,
    count: i32,
    slant: i32,
    alpha: u8,
) -> Vec<RainStreak> {
    let sc = 0.5 * (sx + sy);
    let mut out = Vec::with_capacity(count.max(0) as usize);
    for i in 0..count.max(0) {
        let h1 = random_u32((i as u32).wrapping_mul(2654435761).wrapping_add(17));
        let h2 = random_u32(h1.wrapping_mul(2246822519).wrapping_add(97));
        let near = (h1 & 3) == 0;
        let speed = if near { 38 } else { 22 };
        let len = if near { 64 + ((h2 % 40) as i32) } else { 36 + ((h2 % 28) as i32) };
        let x0 = (((h1 % (ref_w as u32 + 240)) as i32) - 80 - (local * slant) / 4)
            .rem_euclid(ref_w + 240);
        let rx0 = if x0 < -80 { x0 + ref_w + 240 } else { x0 } as f32 * sx;
        let ry0 = ((((h2 % (ref_h as u32 + 120)) as i32) + local * speed)
            .rem_euclid(ref_h + 120)
            - 60) as f32
            * sy;
        let dx = -((len * slant) as f32 / 100.0) * sx;
        let dy = (len as f32) * sy;
        let rx1 = rx0 + dx;
        let ry1 = ry0 + dy;
        let a = if near { alpha as f32 / 255.0 } else { (alpha as f32 * 0.58) / 255.0 };
        let col = if near {
            [218.0 / 255.0, 226.0 / 255.0, 1.0, a]
        } else {
            [146.0 / 255.0, 152.0 / 255.0, 218.0 / 255.0, a]
        };
        let thick = if near { 2.0 * sc } else { 1.15 * sc };
        out.push(RainStreak {
            seg: [rx0, ry0, rx1, ry1],
            col,
            meta: [thick, rx0.min(rx1), rx0.max(rx1), 0.0],
        });
    }
    out
}

// ---------------------------------------------------------------------------
// Public API: Validate + Multi-Pass GPU Render
// ---------------------------------------------------------------------------

pub fn validate_cinema_shaders() -> Result<String, String> {
    let (device, _queue, info) = get_gpu()?;
    let mut guard = engine_slot()
        .lock()
        .map_err(|_| "cinema engine mutex poisoned".to_string())?;
    if guard.is_none() {
        *guard = Some(build_engine(&device));
    }
    let name = info.name.replace('\\', "\\\\").replace('"', "\\\"");
    Ok(format!(
        "{{\"ok\":true,\"backend\":\"Vulkan\",\"device\":\"{}\",\"shaders\":[\"cinema_mesh_bg.wgsl\",\"cinema_orb.wgsl\",\"cinema_fx.wgsl\"],\"pipelines\":[\"mesh_bg\",\"orb\",\"roi_blur\",\"frosted_glass_card\",\"hex_radar\",\"waveform\",\"rain\",\"sparkle\",\"v3_glass_emblem\",\"post_pack\"]}}",
        name
    ))
}

#[allow(clippy::too_many_arguments)]
fn encode_roi_blur(
    device: &wgpu::Device,
    enc: &mut wgpu::CommandEncoder,
    engine: &CinemaEngine,
    w: u32,
    h: u32,
    x0: u32,
    y0: u32,
    x1: u32,
    y1: u32,
    sigma: f32,
) {
    let bufs = engine.bufs.as_ref().unwrap();
    let sig = sigma.clamp(0.5, MAX_SIGMA);
    let (weights, rad) = blur_weights(sig);
    let x0c = x0.min(w);
    let y0c = y0.min(h);
    let x1c = x1.min(w);
    let y1c = y1.min(h);
    if x1c <= x0c || y1c <= y0c {
        return;
    }

    // Horizontal pass covers vertical halo [y0 - rad .. y1 + rad]
    let hy0 = y0c.saturating_sub(rad);
    let hy1 = (y1c + rad).min(h);
    let ph = RoiBlurParams {
        dims: [w, h, 0, rad],
        roi: [x0c, hy0, x1c, hy1],
        weights,
        pad: [0.0; 3],
    };
    let pv = RoiBlurParams {
        dims: [w, h, 1, rad],
        roi: [x0c, y0c, x1c, y1c],
        weights,
        pad: [0.0; 3],
    };
    let ph_buf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("roi_blur_h_p"),
        contents: bytemuck::bytes_of(&ph),
        usage: wgpu::BufferUsages::STORAGE,
    });
    let pv_buf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("roi_blur_v_p"),
        contents: bytemuck::bytes_of(&pv),
        usage: wgpu::BufferUsages::STORAGE,
    });
    let bg_h = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("roi_blur_bg_h"),
        layout: &engine.bgl_r_r_rw,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: ph_buf.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 2, resource: bufs.tmp.as_entire_binding() },
        ],
    });
    let bg_v = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("roi_blur_bg_v"),
        layout: &engine.bgl_r_r_rw,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: pv_buf.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: bufs.tmp.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 2, resource: bufs.blur.as_entire_binding() },
        ],
    });

    let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
        label: Some("cinema_roi_blur"),
        timestamp_writes: None,
    });
    cp.set_pipeline(&engine.pl_roi_blur);
    cp.set_bind_group(0, &bg_h, &[]);
    cp.dispatch_workgroups(((x1c - x0c) + 7) / 8, ((hy1 - hy0) + 7) / 8, 1);
    cp.set_bind_group(0, &bg_v, &[]);
    cp.dispatch_workgroups(((x1c - x0c) + 7) / 8, ((y1c - y0c) + 7) / 8, 1);
}

fn encode_orbs(
    device: &wgpu::Device,
    enc: &mut wgpu::CommandEncoder,
    engine: &CinemaEngine,
    w: u32,
    h: u32,
    orbs: &[OrbSpec],
) {
    if orbs.is_empty() {
        return;
    }
    let bufs = engine.bufs.as_ref().unwrap();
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
            label: Some("cinema_orb_p"),
            contents: bytemuck::bytes_of(&p),
            usage: wgpu::BufferUsages::UNIFORM,
        });
        let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("cinema_orb_bg"),
            layout: &engine.bgl_u_rw,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
            ],
        });
        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("cinema_orb_pass"),
            timestamp_writes: None,
        });
        cp.set_pipeline(&engine.pl_orb);
        cp.set_bind_group(0, &bg, &[]);
        cp.dispatch_workgroups((w + 7) / 8, (h + 7) / 8, 1);
    }
}

pub fn render_cinema_json(json_str: &str) -> Result<(u32, u32, Vec<u8>), String> {
    let root = parse_json(json_str)?;
    let obj = root.as_obj().ok_or_else(|| "root must be JSON object".to_string())?;
    let w = get_u32(obj, "width", 1280);
    let h = get_u32(obj, "height", 720);
    if w == 0 || h == 0 || (w as u64) * (h as u64) > MAX_PIXELS {
        return Err(format!("invalid dimensions {w}x{h}"));
    }
    let ref_w = get_f32(obj, "ref_width", w as f32).max(1.0);
    let ref_h = get_f32(obj, "ref_height", h as f32).max(1.0);
    let sx = (w as f32) / ref_w;
    let sy = (h as f32) / ref_h;
    let sc = 0.5 * (sx + sy);
    let frame_seed = get_u32(obj, "frame", 0);
    let post_grain = get_f32(obj, "grain", 0.0);
    let fade = get_rgba(obj, "fade", [0.0, 0.0, 0.0, 0.0]);

    let (device, queue, _info) = get_gpu()?;
    let mut guard = engine_slot()
        .lock()
        .map_err(|_| "cinema engine mutex poisoned".to_string())?;
    if guard.is_none() {
        *guard = Some(build_engine(&device));
    }
    let engine = guard.as_mut().unwrap();
    engine.ensure_bufs(&device, w, h);

    let wg_x = (w + 7) / 8;
    let wg_y = (h + 7) / 8;

    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor {
        label: Some("cinema_frame_enc"),
    });

    // Pass 1: Mesh background (always runs to initialize GPU framebuffer)
    {
        let (preset, local, intensity, bg_grain, tint) =
            if let Some(bg) = obj.get("mesh_bg").and_then(|v| v.as_obj()) {
                (
                    get_u32(bg, "preset", 0),
                    get_f32(bg, "local", 0.0),
                    get_f32(bg, "intensity", 0.0),
                    get_f32(bg, "grain", 0.0),
                    get_rgb(bg, "tint", [0.0, 0.0, 0.0]),
                )
            } else {
                (0, 0.0, 0.0, 0.0, [0.0, 0.0, 0.0])
            };
        let p = MeshBgParams {
            dims: [w, h, preset, frame_seed],
            anim: [local, intensity, bg_grain, 0.0],
            tint: [tint[0], tint[1], tint[2], 0.0],
        };
        let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("mesh_bg_p"),
            contents: bytemuck::bytes_of(&p),
            usage: wgpu::BufferUsages::UNIFORM,
        });
        let bufs = engine.bufs.as_ref().unwrap();
        let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("mesh_bg_bg"),
            layout: &engine.bgl_u_rw,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
            ],
        });
        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("mesh_bg_pass"),
            timestamp_writes: None,
        });
        cp.set_pipeline(&engine.pl_mesh_bg);
        cp.set_bind_group(0, &bg, &[]);
        cp.dispatch_workgroups(wg_x, wg_y, 1);
    }

    // Pass 2..N: Ordered cinema passes (batching adjacent orbs automatically)
    let mut pending_orbs: Vec<OrbSpec> = Vec::new();
    if let Some(passes) = obj.get("passes").and_then(|v| v.as_arr()) {
        for item in passes {
            let Some(pm) = item.as_obj() else { continue };
            let kind = pm.get("type").and_then(|v| v.as_str()).unwrap_or("");
            if kind == "orb" {
                let cx = get_f32(pm, "cx", ref_w * 0.5) * sx;
                let cy = get_f32(pm, "cy", ref_h * 0.5) * sy;
                let rad = get_f32(pm, "radius", 100.0) * sc;
                let rot_rad = if pm.contains_key("rot_q16") {
                    get_f32(pm, "rot_q16", 0.0) * (TWO_PI / 65536.0)
                } else {
                    get_f32(pm, "rot_deg", 0.0) * DEG_TO_RAD
                };
                let palette = get_f32(pm, "palette", 0.0);
                let alpha = (get_f32(pm, "alpha", 255.0) / 255.0).clamp(0.0, 1.0);
                let soft_edge = get_f32(pm, "soft_edge", 0.0);
                pending_orbs.push(OrbSpec {
                    geom: [cx, cy, rad, rot_rad],
                    style: [palette, alpha, soft_edge, 0.0],
                });
                continue;
            }

            if !pending_orbs.is_empty() {
                encode_orbs(&device, &mut enc, engine, w, h, &pending_orbs);
                pending_orbs.clear();
            }

            match kind {
                "frosted_card" => {
                    let x = get_f32(pm, "x", 242.0) * sx;
                    let y = get_f32(pm, "y", 200.0) * sy;
                    let cw = get_f32(pm, "w", 796.0) * sx;
                    let ch = get_f32(pm, "h", 320.0) * sy;
                    let rad = get_f32(pm, "radius", 22.0) * sc;
                    let sigma = (get_f32(pm, "sigma", 10.0) * sc).min(MAX_SIGMA);
                    let rim_alpha = get_f32(pm, "rim_alpha", 0.78);
                    let shadow_alpha = get_f32(pm, "shadow_alpha", 0.45);
                    let ui_style = get_u32(pm, "ui_style", 1);
                    let tint = get_rgba(pm, "tint", [18.0 / 255.0, 14.0 / 255.0, 32.0 / 255.0, 145.0 / 255.0]);

                    let bx0 = (x - 4.0).max(0.0) as u32;
                    let by0 = (y - 4.0).max(0.0) as u32;
                    let bx1 = ((x + cw + 4.0).ceil() as u32).min(w);
                    let by1 = ((y + ch + 4.0).ceil() as u32).min(h);
                    encode_roi_blur(&device, &mut enc, engine, w, h, bx0, by0, bx1, by1, sigma);

                    let p = GlassCardParams {
                        dims: [w, h, ui_style, 0],
                        rect: [x + cw * 0.5, y + ch * 0.5, cw * 0.5, ch * 0.5],
                        style: [rad, rim_alpha, shadow_alpha, sc],
                        tint,
                    };
                    let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("glass_card_p"),
                        contents: bytemuck::bytes_of(&p),
                        usage: wgpu::BufferUsages::UNIFORM,
                    });
                    let bufs = engine.bufs.as_ref().unwrap();
                    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                        label: Some("glass_card_bg"),
                        layout: &engine.bgl_u_r_rw,
                        entries: &[
                            wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                            wgpu::BindGroupEntry { binding: 1, resource: bufs.blur.as_entire_binding() },
                            wgpu::BindGroupEntry { binding: 2, resource: bufs.fb.as_entire_binding() },
                        ],
                    });
                    let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                        label: Some("glass_card_pass"),
                        timestamp_writes: None,
                    });
                    cp.set_pipeline(&engine.pl_glass_card);
                    cp.set_bind_group(0, &bg, &[]);
                    cp.dispatch_workgroups(wg_x, wg_y, 1);
                }
                "v3_glass" => {
                    let cx = get_f32(pm, "cx", ref_w * 0.5) * sx;
                    let cy = get_f32(pm, "cy", ref_h * 0.5) * sy;
                    let esc = get_f32(pm, "scale", 1.0) * sc;
                    let alpha = (get_f32(pm, "alpha", 235.0) / 255.0).clamp(0.0, 1.0);
                    let sigma = (get_f32(pm, "sigma", 8.0) * sc).min(MAX_SIGMA);

                    let bx0 = (cx - 265.0 * esc).max(0.0) as u32;
                    let by0 = (cy - 170.0 * esc).max(0.0) as u32;
                    let bx1 = ((cx + 265.0 * esc).ceil() as u32).min(w);
                    let by1 = ((cy + 170.0 * esc).ceil() as u32).min(h);
                    encode_roi_blur(&device, &mut enc, engine, w, h, bx0, by0, bx1, by1, sigma);

                    let p = V3EmblemParams {
                        dims: [w, h, 0, 0],
                        geom: [cx, cy, esc, alpha],
                    };
                    let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("v3_emblem_p"),
                        contents: bytemuck::bytes_of(&p),
                        usage: wgpu::BufferUsages::UNIFORM,
                    });
                    let bufs = engine.bufs.as_ref().unwrap();
                    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                        label: Some("v3_emblem_bg"),
                        layout: &engine.bgl_u_r_rw,
                        entries: &[
                            wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                            wgpu::BindGroupEntry { binding: 1, resource: bufs.blur.as_entire_binding() },
                            wgpu::BindGroupEntry { binding: 2, resource: bufs.fb.as_entire_binding() },
                        ],
                    });
                    let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                        label: Some("v3_emblem_pass"),
                        timestamp_writes: None,
                    });
                    cp.set_pipeline(&engine.pl_v3_emblem);
                    cp.set_bind_group(0, &bg, &[]);
                    cp.dispatch_workgroups(wg_x, wg_y, 1);
                }
                "hex_radar" => {
                    let cx = get_f32(pm, "cx", ref_w * 0.5) * sx;
                    let cy = get_f32(pm, "cy", ref_h * 0.5) * sy;
                    let rad_ref = get_f32(pm, "radius", 192.0);
                    let rad = rad_ref * sc;
                    let local = get_f32(pm, "local", 0.0);
                    let p = HexRadarParams {
                        dims: [w, h, 0, 0],
                        geom: [cx, cy, rad, local],
                        extra: [sc, 900.0 * sc, 0.0, 0.0],
                    };
                    let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("hex_radar_p"),
                        contents: bytemuck::bytes_of(&p),
                        usage: wgpu::BufferUsages::UNIFORM,
                    });
                    let bufs = engine.bufs.as_ref().unwrap();
                    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                        label: Some("hex_radar_bg"),
                        layout: &engine.bgl_u_rw,
                        entries: &[
                            wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                            wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
                        ],
                    });
                    let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                        label: Some("hex_radar_pass"),
                        timestamp_writes: None,
                    });
                    cp.set_pipeline(&engine.pl_hex_radar);
                    cp.set_bind_group(0, &bg, &[]);
                    cp.dispatch_workgroups(wg_x, wg_y, 1);
                    drop(cp);

                    // Match cinema_fx.rt: center royal amethyst pinwheel orb
                    let orb_r = (rad_ref / 5.0).max(16.0) * sc;
                    let center_orb = OrbSpec {
                        geom: [cx, cy, orb_r, local * 2400.0 * (TWO_PI / 65536.0)],
                        style: [3.0, 250.0 / 255.0, 0.0, 0.0],
                    };
                    encode_orbs(&device, &mut enc, engine, w, h, &[center_orb]);
                }
                "waveform" => {
                    let cx = get_f32(pm, "cx", ref_w * 0.5) * sx;
                    let cy = get_f32(pm, "cy", ref_h * 0.5) * sy;
                    let wf_w = get_f32(pm, "width", 900.0) * sx;
                    let max_h = get_f32(pm, "max_h", 290.0) * sy;
                    let local = get_f32(pm, "local", 0.0);
                    let mode = get_u32(pm, "mode", 1);
                    let p = WaveformParams {
                        dims: [w, h, mode, 0],
                        geom: [cx, cy, wf_w, max_h],
                        anim: [local, sc, 0.0, 0.0],
                    };
                    let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("waveform_p"),
                        contents: bytemuck::bytes_of(&p),
                        usage: wgpu::BufferUsages::UNIFORM,
                    });
                    let bufs = engine.bufs.as_ref().unwrap();
                    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                        label: Some("waveform_bg"),
                        layout: &engine.bgl_u_rw,
                        entries: &[
                            wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                            wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
                        ],
                    });
                    let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                        label: Some("waveform_pass"),
                        timestamp_writes: None,
                    });
                    cp.set_pipeline(&engine.pl_waveform);
                    cp.set_bind_group(0, &bg, &[]);
                    cp.dispatch_workgroups(wg_x, wg_y, 1);
                }
                "rain" => {
                    let count = get_u32(pm, "count", 120).min(512) as i32;
                    let slant = get_f32(pm, "slant", 26.0) as i32;
                    let alpha = get_u32(pm, "alpha", 175).min(255) as u8;
                    let local = get_f32(pm, "local", 0.0) as i32;
                    let streaks = build_rain_streaks(
                        ref_w as i32,
                        ref_h as i32,
                        sx,
                        sy,
                        local,
                        count,
                        slant,
                        alpha,
                    );
                    if !streaks.is_empty() {
                        let hdr = RainHeader {
                            dims: [w, h, streaks.len() as u32, 0],
                            style: [sc, 0.0, 0.0, 0.0],
                        };
                        let hbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                            label: Some("rain_hdr"),
                            contents: bytemuck::bytes_of(&hdr),
                            usage: wgpu::BufferUsages::UNIFORM,
                        });
                        let sbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                            label: Some("rain_streaks"),
                            contents: bytemuck::cast_slice(&streaks),
                            usage: wgpu::BufferUsages::STORAGE,
                        });
                        let bufs = engine.bufs.as_ref().unwrap();
                        let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                            label: Some("rain_bg"),
                            layout: &engine.bgl_u_r_rw,
                            entries: &[
                                wgpu::BindGroupEntry { binding: 0, resource: hbuf.as_entire_binding() },
                                wgpu::BindGroupEntry { binding: 1, resource: sbuf.as_entire_binding() },
                                wgpu::BindGroupEntry { binding: 2, resource: bufs.fb.as_entire_binding() },
                            ],
                        });
                        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                            label: Some("rain_pass"),
                            timestamp_writes: None,
                        });
                        cp.set_pipeline(&engine.pl_rain);
                        cp.set_bind_group(0, &bg, &[]);
                        cp.dispatch_workgroups(wg_x, wg_y, 1);
                    }
                }
                "sparkle" => {
                    let preset = get_u32(pm, "preset", 0);
                    let alpha = (get_f32(pm, "alpha", 255.0) / 255.0).clamp(0.0, 1.0);
                    let local = get_f32(pm, "local", 0.0);
                    let p = SparkleParams {
                        dims: [w, h, preset, 0],
                        anim: [local, alpha, sx, sy],
                    };
                    let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("sparkle_p"),
                        contents: bytemuck::bytes_of(&p),
                        usage: wgpu::BufferUsages::UNIFORM,
                    });
                    let bufs = engine.bufs.as_ref().unwrap();
                    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                        label: Some("sparkle_bg"),
                        layout: &engine.bgl_u_rw,
                        entries: &[
                            wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                            wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
                        ],
                    });
                    let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
                        label: Some("sparkle_pass"),
                        timestamp_writes: None,
                    });
                    cp.set_pipeline(&engine.pl_sparkle);
                    cp.set_bind_group(0, &bg, &[]);
                    cp.dispatch_workgroups(wg_x, wg_y, 1);
                }
                _ => {}
            }
        }
    }
    if !pending_orbs.is_empty() {
        encode_orbs(&device, &mut enc, engine, w, h, &pending_orbs);
    }

    // Final pass: Fade + optional 35mm film grain + pack vec4<f32> -> RGBA8 u32
    {
        let p = PostPackParams {
            dims: [w, h, frame_seed, 0],
            fade,
            extra: [post_grain, 0.0, 0.0, 0.0],
        };
        let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("post_pack_p"),
            contents: bytemuck::bytes_of(&p),
            usage: wgpu::BufferUsages::UNIFORM,
        });
        let bufs = engine.bufs.as_ref().unwrap();
        let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("post_pack_bg"),
            layout: &engine.bgl_u_r_rw,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: bufs.fb.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 2, resource: bufs.packed.as_entire_binding() },
            ],
        });
        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("post_pack_pass"),
            timestamp_writes: None,
        });
        cp.set_pipeline(&engine.pl_post_pack);
        cp.set_bind_group(0, &bg, &[]);
        cp.dispatch_workgroups(wg_x, wg_y, 1);
    }

    let bufs = engine.bufs.as_ref().unwrap();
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
        _ => return Err("cinema staging readback failed".to_string()),
    }
    let data = slice.get_mapped_range().to_vec();
    bufs.staging.unmap();
    Ok((w, h, data))
}
