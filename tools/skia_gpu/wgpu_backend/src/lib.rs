//! rr_wgpu - real wgpu -> Vulkan compute + render pipelines exposed as a C ABI.
//!
//! Pipelines:
//!   - Compute: linear gradient (WGSL compute shader -> storage buffer)
//!   - Compute: separable Gaussian blur (2 dispatches, f32 vec4 storage buffers)
//!   - Compute: swirl plasma kernel (WGSL)
//!   - Render:  colored/z-buffered triangle rasterization (vertex+index buffers,
//!              Depth32Float depth test, Rgba8Unorm target, alpha blending)
//!
//! All GPU work runs on the Vulkan backend (on this devbox: Mesa llvmpipe
//! software Vulkan ICD — a real Vulkan driver executing real SPIR-V shaders on
//! CPU-emulated Vulkan; there is no physical GPU /dev/dri present).

use std::sync::mpsc;
use std::sync::{Mutex, OnceLock};

use bytemuck::{Pod, Zeroable};
use wgpu::util::DeviceExt;

pub mod cinema;
pub mod ui_gpu;

pub(crate) const MAX_PIXELS: u64 = 64_000_000;
pub(crate) const MAX_SIGMA: f32 = 32.0 / 3.0; // radius = ceil(3*sigma) capped at 32

struct GpuState {
    device: wgpu::Device,
    queue: wgpu::Queue,
    info: wgpu::AdapterInfo,
}

static GPU: OnceLock<Mutex<Option<GpuState>>> = OnceLock::new();

fn slot() -> &'static Mutex<Option<GpuState>> {
    GPU.get_or_init(|| Mutex::new(None))
}

pub fn init_gpu() -> Result<(), String> {
    let mut guard = slot().lock().map_err(|_| "GPU mutex poisoned".to_string())?;
    if guard.is_some() {
        return Ok(());
    }
    let instance = wgpu::Instance::new(&wgpu::InstanceDescriptor {
        backends: wgpu::Backends::VULKAN,
        ..Default::default()
    });
    let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
        power_preference: wgpu::PowerPreference::None,
        compatible_surface: None,
        force_fallback_adapter: false,
    }))
    .ok_or_else(|| "no Vulkan adapter available".to_string())?;
    let info = adapter.get_info();
    if info.backend != wgpu::Backend::Vulkan {
        return Err(format!("adapter backend is {:?}, expected Vulkan", info.backend));
    }
    let limits = adapter.limits();
    let (device, queue) = pollster::block_on(adapter.request_device(
        &wgpu::DeviceDescriptor {
            label: Some("rr_wgpu"),
            required_features: wgpu::Features::empty(),
            required_limits: limits,
            memory_hints: wgpu::MemoryHints::Performance,
        },
        None,
    ))
    .map_err(|e| format!("request_device failed: {e}"))?;
    *guard = Some(GpuState { device, queue, info });
    Ok(())
}

pub(crate) fn get_gpu() -> Result<(wgpu::Device, wgpu::Queue, wgpu::AdapterInfo), String> {
    init_gpu()?;
    let guard = slot().lock().map_err(|_| "GPU mutex poisoned".to_string())?;
    let st = guard.as_ref().ok_or_else(|| "GPU not initialized".to_string())?;
    Ok((st.device.clone(), st.queue.clone(), st.info.clone()))
}

pub fn backend_name(info: &wgpu::AdapterInfo) -> &'static str {
    match info.backend {
        wgpu::Backend::Vulkan => "Vulkan",
        wgpu::Backend::Metal => "Metal",
        wgpu::Backend::Dx12 => "Dx12",
        wgpu::Backend::Gl => "Gl",
        wgpu::Backend::BrowserWebGpu => "BrowserWebGpu",
        wgpu::Backend::Empty => "Empty",
    }
}

pub fn device_type_name(t: wgpu::DeviceType) -> &'static str {
    match t {
        wgpu::DeviceType::DiscreteGpu => "DiscreteGpu",
        wgpu::DeviceType::IntegratedGpu => "IntegratedGpu",
        wgpu::DeviceType::VirtualGpu => "VirtualGpu",
        wgpu::DeviceType::Cpu => "Cpu",
        wgpu::DeviceType::Other => "Other",
    }
}

pub fn gpu_info_json() -> Result<String, String> {
    let (_d, _q, info) = get_gpu()?;
    let name = info.name.replace('\\', "\\\\").replace('"', "\\\"");
    let driver = info.driver.replace('\\', "\\\\").replace('"', "\\\"");
    let driver_info = info.driver_info.replace('\\', "\\\\").replace('"', "\\\"");
    Ok(format!(
        "{{\"backend\":\"{}\",\"name\":\"{}\",\"vendor\":{},\"device\":{},\"device_type\":\"{}\",\"driver\":\"{}\",\"driver_info\":\"{}\"}}",
        backend_name(&info), name, info.vendor, info.device,
        device_type_name(info.device_type), driver, driver_info
    ))
}

// ---------------------------------------------------------------------------
// Readback helpers
// ---------------------------------------------------------------------------

fn read_buffer(device: &wgpu::Device, queue: &wgpu::Queue, src: &wgpu::Buffer, size: usize) -> Option<Vec<u8>> {
    let staging = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("rr_wgpu_readback"),
        size: size as u64,
        usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
        mapped_at_creation: false,
    });
    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("rr_wgpu_copy") });
    enc.copy_buffer_to_buffer(src, 0, &staging, 0, size as u64);
    queue.submit(Some(enc.finish()));
    let slice = staging.slice(..);
    let (tx, rx) = mpsc::channel();
    slice.map_async(wgpu::MapMode::Read, move |r| {
        let _ = tx.send(r);
    });
    let _ = device.poll(wgpu::Maintain::Wait);
    match rx.recv() {
        Ok(Ok(())) => {}
        _ => return None,
    }
    let data = slice.get_mapped_range().to_vec();
    staging.unmap();
    Some(data)
}

pub(crate) fn storage_bgl_entry(binding: u32, read_only: bool) -> wgpu::BindGroupLayoutEntry {
    wgpu::BindGroupLayoutEntry {
        binding,
        visibility: wgpu::ShaderStages::COMPUTE,
        ty: wgpu::BindingType::Buffer {
            ty: wgpu::BufferBindingType::Storage { read_only },
            has_dynamic_offset: false,
            min_binding_size: None,
        },
        count: None,
    }
}

// ---------------------------------------------------------------------------
// 1) Linear gradient compute pipeline
// ---------------------------------------------------------------------------

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct GradParams {
    p0: [f32; 4], // x0, y0, 0, 0
    p1: [f32; 4], // x1, y1, 0, 0
    c0: [f32; 4], // straight rgba 0..1
    c1: [f32; 4],
    dims: [u32; 4], // w, h, 0, 0
}

const GRAD_WGSL: &str = r#"
struct GradParams {
    p0: vec4<f32>,
    p1: vec4<f32>,
    c0: vec4<f32>,
    c1: vec4<f32>,
    dims: vec4<u32>,
};
@group(0) @binding(0) var<uniform> params: GradParams;
@group(0) @binding(1) var<storage, read_write> out_pix: array<u32>;

@compute @workgroup_size(8, 8, 1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = params.dims.x;
    let h = params.dims.y;
    if (gid.x >= w || gid.y >= h) { return; }
    let p = vec2<f32>(f32(gid.x) + 0.5, f32(gid.y) + 0.5);
    let d = params.p1.xy - params.p0.xy;
    let den = max(dot(d, d), 1e-12);
    var t = dot(p - params.p0.xy, d) / den;
    t = clamp(t, 0.0, 1.0);
    let c = mix(params.c0, params.c1, t);
    let r = u32(clamp(c.r, 0.0, 1.0) * 255.0 + 0.5);
    let g = u32(clamp(c.g, 0.0, 1.0) * 255.0 + 0.5);
    let b = u32(clamp(c.b, 0.0, 1.0) * 255.0 + 0.5);
    let a = u32(clamp(c.a, 0.0, 1.0) * 255.0 + 0.5);
    out_pix[gid.y * w + gid.x] = r | (g << 8u) | (b << 16u) | (a << 24u);
}
"#;

fn gpu_linear_gradient(
    w: u32, h: u32, x0: f32, y0: f32, x1: f32, y1: f32,
    c0: [f32; 4], c1: [f32; 4],
) -> Result<Vec<u8>, String> {
    let (device, queue, _info) = get_gpu()?;
    let n = (w as usize) * (h as usize);
    let params = GradParams {
        p0: [x0, y0, 0.0, 0.0], p1: [x1, y1, 0.0, 0.0],
        c0, c1, dims: [w, h, 0, 0],
    };
    let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("grad_params"),
        contents: bytemuck::bytes_of(&params),
        usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
    });
    let out_buf = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("grad_out"),
        size: (n * 4) as u64,
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        mapped_at_creation: false,
    });
    let shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("grad_wgsl"),
        source: wgpu::ShaderSource::Wgsl(GRAD_WGSL.into()),
    });
    let bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("grad_bgl"),
        entries: &[
            wgpu::BindGroupLayoutEntry {
                binding: 0,
                visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer {
                    ty: wgpu::BufferBindingType::Uniform,
                    has_dynamic_offset: false,
                    min_binding_size: None,
                },
                count: None,
            },
            storage_bgl_entry(1, false),
        ],
    });
    let pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("grad_pl"),
        bind_group_layouts: &[&bgl],
        push_constant_ranges: &[],
    });
    let pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: Some("grad_pipeline"),
        layout: Some(&pl),
        module: &shader,
        entry_point: Some("main"),
        compilation_options: Default::default(),
        cache: None,
    });
    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("grad_bg"),
        layout: &bgl,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: out_buf.as_entire_binding() },
        ],
    });
    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("grad_enc") });
    {
        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor { label: Some("grad_pass"), timestamp_writes: None });
        cp.set_pipeline(&pipeline);
        cp.set_bind_group(0, &bg, &[]);
        cp.dispatch_workgroups((w + 7) / 8, (h + 7) / 8, 1);
    }
    queue.submit(Some(enc.finish()));
    read_buffer(&device, &queue, &out_buf, n * 4).ok_or_else(|| "gradient readback failed".to_string())
}

// ---------------------------------------------------------------------------
// 2) Separable Gaussian blur compute pipeline (f32 vec4 storage buffers)
// ---------------------------------------------------------------------------

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct BlurParams {
    dims: [u32; 4],       // w, h, dir (0=horizontal, 1=vertical), radius
    weights: [f32; 65],   // kernel weights, index = i + radius
    pad: [f32; 3],
}

const BLUR_WGSL: &str = r#"
struct BlurParams {
    dims: vec4<u32>,
    weights: array<f32, 65>,
    pad0: f32,
    pad1: f32,
    pad2: f32,
};
@group(0) @binding(0) var<storage, read> params: BlurParams;
@group(0) @binding(1) var<storage, read> inp: array<vec4<f32>>;
@group(0) @binding(2) var<storage, read_write> outp: array<vec4<f32>>;

@compute @workgroup_size(8, 8, 1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = params.dims.x;
    let h = params.dims.y;
    let dir = params.dims.z;
    let radius = i32(params.dims.w);
    if (gid.x >= w || gid.y >= h) { return; }
    var acc = vec4<f32>(0.0, 0.0, 0.0, 0.0);
    let ix = i32(gid.x);
    let iy = i32(gid.y);
    for (var i = -radius; i <= radius; i = i + 1) {
        let wt = params.weights[u32(i + radius)];
        var sx = ix;
        var sy = iy;
        if (dir == 0u) {
            sx = clamp(ix + i, 0, i32(w) - 1);
        } else {
            sy = clamp(iy + i, 0, i32(h) - 1);
        }
        let c = inp[u32(sy) * w + u32(sx)];
        acc = acc + c * wt;
    }
    outp[gid.y * w + gid.x] = acc;
}
"#;

pub(crate) fn blur_weights(sigma: f32) -> ([f32; 65], u32) {
    let radius = ((sigma * 3.0).ceil() as i32).clamp(1, 32) as u32;
    let mut w = [0.0f32; 65];
    let sd = sigma as f64;
    let inv2s2 = 1.0f64 / (2.0 * sd * sd);
    let mut sum = 0.0f64;
    for i in -(radius as i32)..=(radius as i32) {
        let v = (-(i as f64) * (i as f64) * inv2s2).exp();
        w[(i + radius as i32) as usize] = v as f32;
        sum += v;
    }
    if sum <= 0.0 { sum = 1.0; }
    for i in 0..(2 * radius as usize + 1) {
        w[i] = (w[i] as f64 / sum) as f32;
    }
    (w, radius)
}

fn gpu_blur_rgba(w: u32, h: u32, sigma: f32, inp: &[u8]) -> Result<Vec<u8>, String> {
    let (device, queue, _info) = get_gpu()?;
    let n = (w as usize) * (h as usize);
    if sigma <= 0.01 {
        return Ok(inp.to_vec());
    }
    let sig = sigma.min(MAX_SIGMA);
    // Convert straight RGBA8 -> premultiplied f32 rgba
    let mut premul = Vec::with_capacity(n);
    for i in 0..n {
        let r = inp[4 * i] as f32 / 255.0;
        let g = inp[4 * i + 1] as f32 / 255.0;
        let b = inp[4 * i + 2] as f32 / 255.0;
        let a = inp[4 * i + 3] as f32 / 255.0;
        premul.push([r * a, g * a, b * a, a]);
    }
    let (weights, radius) = blur_weights(sig);
    let mk_params = |dir: u32| BlurParams { dims: [w, h, dir, radius], weights, pad: [0.0; 3] };
    let params_h = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("blur_params_h"),
        contents: bytemuck::bytes_of(&mk_params(0)),
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
    });
    let params_v = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("blur_params_v"),
        contents: bytemuck::bytes_of(&mk_params(1)),
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
    });
    let in_buf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("blur_in"),
        contents: bytemuck::cast_slice(&premul),
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
    });
    let byte_len = (n * 16) as u64;
    let tmp_buf = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("blur_tmp"), size: byte_len,
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        mapped_at_creation: false,
    });
    let out_buf = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("blur_out"), size: byte_len,
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        mapped_at_creation: false,
    });
    let shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("blur_wgsl"),
        source: wgpu::ShaderSource::Wgsl(BLUR_WGSL.into()),
    });
    let bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("blur_bgl"),
        entries: &[storage_bgl_entry(0, true), storage_bgl_entry(1, true), storage_bgl_entry(2, false)],
    });
    let pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("blur_pl"),
        bind_group_layouts: &[&bgl],
        push_constant_ranges: &[],
    });
    let pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: Some("blur_pipeline"),
        layout: Some(&pl),
        module: &shader,
        entry_point: Some("main"),
        compilation_options: Default::default(),
        cache: None,
    });
    let bg_h = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("blur_bg_h"),
        layout: &bgl,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: params_h.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: in_buf.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 2, resource: tmp_buf.as_entire_binding() },
        ],
    });
    let bg_v = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("blur_bg_v"),
        layout: &bgl,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: params_v.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: tmp_buf.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 2, resource: out_buf.as_entire_binding() },
        ],
    });
    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("blur_enc") });
    {
        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor { label: Some("blur_pass"), timestamp_writes: None });
        cp.set_pipeline(&pipeline);
        cp.set_bind_group(0, &bg_h, &[]);
        cp.dispatch_workgroups((w + 7) / 8, (h + 7) / 8, 1);
        cp.set_bind_group(0, &bg_v, &[]);
        cp.dispatch_workgroups((w + 7) / 8, (h + 7) / 8, 1);
    }
    queue.submit(Some(enc.finish()));
    let raw = read_buffer(&device, &queue, &out_buf, n * 16).ok_or_else(|| "blur readback failed".to_string())?;
    let mut out = vec![0u8; n * 4];
    for i in 0..n {
        let pr = f32::from_le_bytes(raw[16 * i..16 * i + 4].try_into().unwrap());
        let pg = f32::from_le_bytes(raw[16 * i + 4..16 * i + 8].try_into().unwrap());
        let pb = f32::from_le_bytes(raw[16 * i + 8..16 * i + 12].try_into().unwrap());
        let a = f32::from_le_bytes(raw[16 * i + 12..16 * i + 16].try_into().unwrap());
        let (r, g, b) = if a > 1e-6 { (pr / a, pg / a, pb / a) } else { (0.0, 0.0, 0.0) };
        out[4 * i] = (r.clamp(0.0, 1.0) * 255.0 + 0.5) as u8;
        out[4 * i + 1] = (g.clamp(0.0, 1.0) * 255.0 + 0.5) as u8;
        out[4 * i + 2] = (b.clamp(0.0, 1.0) * 255.0 + 0.5) as u8;
        out[4 * i + 3] = (a.clamp(0.0, 1.0) * 255.0 + 0.5) as u8;
    }
    Ok(out)
}

// ---------------------------------------------------------------------------
// 3) Swirl plasma compute kernel (matches CPU float32 reference)
// ---------------------------------------------------------------------------

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct PlasmaParams {
    p: [f32; 4], // w, h, time, 0
}

const PLASMA_WGSL: &str = r#"
struct PlasmaParams { p: vec4<f32> };
@group(0) @binding(0) var<uniform> params: PlasmaParams;
@group(0) @binding(1) var<storage, read_write> out_pix: array<u32>;

@compute @workgroup_size(8, 8, 1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let w = params.p.x;
    let h = params.p.y;
    let t = params.p.z;
    if (gid.x >= u32(w) || gid.y >= u32(h)) { return; }
    let px = f32(gid.x) + 0.5;
    let py = f32(gid.y) + 0.5;
    let u = (px - w * 0.5) / (h * 0.5);
    let v = (py - h * 0.5) / (h * 0.5);
    let r = sqrt(u * u + v * v);
    let ang = atan2(v, u) + 2.5 * exp(-r * 2.0) + t;
    let su = r * cos(ang);
    let sv = r * sin(ang);
    let rr = clamp(0.5 + 0.5 * sin(su * 6.0 + t * 1.3), 0.0, 1.0);
    let gg = clamp(0.5 + 0.5 * sin(sv * 6.0 - t * 0.9 + 2.094), 0.0, 1.0);
    let bb = clamp(0.5 + 0.5 * sin((su + sv) * 5.0 + t * 0.7 + 4.188), 0.0, 1.0);
    let r8 = u32(rr * 255.0 + 0.5);
    let g8 = u32(gg * 255.0 + 0.5);
    let b8 = u32(bb * 255.0 + 0.5);
    out_pix[gid.y * u32(w) + gid.x] = r8 | (g8 << 8u) | (b8 << 16u) | (255u << 24u);
}
"#;

fn gpu_swirl_plasma(w: u32, h: u32, time: f32) -> Result<Vec<u8>, String> {
    let (device, queue, _info) = get_gpu()?;
    let n = (w as usize) * (h as usize);
    let params = PlasmaParams { p: [w as f32, h as f32, time, 0.0] };
    let pbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("plasma_params"),
        contents: bytemuck::bytes_of(&params),
        usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
    });
    let out_buf = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("plasma_out"), size: (n * 4) as u64,
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        mapped_at_creation: false,
    });
    let shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("plasma_wgsl"),
        source: wgpu::ShaderSource::Wgsl(PLASMA_WGSL.into()),
    });
    let bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("plasma_bgl"),
        entries: &[
            wgpu::BindGroupLayoutEntry {
                binding: 0, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer {
                    ty: wgpu::BufferBindingType::Uniform, has_dynamic_offset: false, min_binding_size: None,
                },
                count: None,
            },
            storage_bgl_entry(1, false),
        ],
    });
    let pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("plasma_pl"), bind_group_layouts: &[&bgl], push_constant_ranges: &[],
    });
    let pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: Some("plasma_pipeline"), layout: Some(&pl), module: &shader,
        entry_point: Some("main"), compilation_options: Default::default(), cache: None,
    });
    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("plasma_bg"), layout: &bgl,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: pbuf.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: out_buf.as_entire_binding() },
        ],
    });
    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("plasma_enc") });
    {
        let mut cp = enc.begin_compute_pass(&wgpu::ComputePassDescriptor { label: Some("plasma_pass"), timestamp_writes: None });
        cp.set_pipeline(&pipeline);
        cp.set_bind_group(0, &bg, &[]);
        cp.dispatch_workgroups((w + 7) / 8, (h + 7) / 8, 1);
    }
    queue.submit(Some(enc.finish()));
    read_buffer(&device, &queue, &out_buf, n * 4).ok_or_else(|| "plasma readback failed".to_string())
}

// ---------------------------------------------------------------------------
// 4) Render pipeline: colored triangle mesh with depth test + alpha blending
// ---------------------------------------------------------------------------

const TRI_WGSL: &str = r#"
struct VOut {
    @builtin(position) clip: vec4<f32>,
    @location(0) color: vec4<f32>,
};

@vertex
fn vs_main(@location(0) pos: vec3<f32>, @location(1) color: vec4<f32>) -> VOut {
    var o: VOut;
    o.clip = vec4<f32>(pos, 1.0);
    o.color = color;
    return o;
}

@fragment
fn fs_main(i: VOut) -> @location(0) vec4<f32> {
    return i.color;
}
"#;

fn gpu_draw_tris(
    w: u32, h: u32,
    verts: &[f32], n_verts: usize,
    indices: &[u32], n_indices: usize,
) -> Result<Vec<u8>, String> {
    let (device, queue, _info) = get_gpu()?;
    if n_indices == 0 {
        return Ok(vec![0u8; (w as usize) * (h as usize) * 4]);
    }
    // Convert pixel coords -> NDC (x/w*2-1, 1-y/h*2), keep z, keep RGBA
    let mut vdata: Vec<[f32; 7]> = Vec::with_capacity(n_verts);
    for i in 0..n_verts {
        let x = verts[i * 7];
        let y = verts[i * 7 + 1];
        let z = verts[i * 7 + 2];
        let nx = x / (w as f32) * 2.0 - 1.0;
        let ny = 1.0 - y / (h as f32) * 2.0;
        vdata.push([nx, ny, z, verts[i * 7 + 3], verts[i * 7 + 4], verts[i * 7 + 5], verts[i * 7 + 6]]);
    }
    let color_tex = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("tri_color"),
        size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba8Unorm,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC,
        view_formats: &[],
    });
    let color_view = color_tex.create_view(&wgpu::TextureViewDescriptor::default());
    let depth_tex = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("tri_depth"),
        size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Depth32Float,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let depth_view = depth_tex.create_view(&wgpu::TextureViewDescriptor::default());
    let vbuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("tri_vbuf"),
        contents: bytemuck::cast_slice(&vdata),
        usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
    });
    let ibuf = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("tri_ibuf"),
        contents: bytemuck::cast_slice(&indices[..n_indices]),
        usage: wgpu::BufferUsages::INDEX | wgpu::BufferUsages::COPY_DST,
    });
    let shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("tri_wgsl"),
        source: wgpu::ShaderSource::Wgsl(TRI_WGSL.into()),
    });
    let pl = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("tri_pl"), bind_group_layouts: &[], push_constant_ranges: &[],
    });
    let vlayout = wgpu::VertexBufferLayout {
        array_stride: 28,
        step_mode: wgpu::VertexStepMode::Vertex,
        attributes: &[
            wgpu::VertexAttribute { format: wgpu::VertexFormat::Float32x3, offset: 0, shader_location: 0 },
            wgpu::VertexAttribute { format: wgpu::VertexFormat::Float32x4, offset: 12, shader_location: 1 },
        ],
    };
    let pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("tri_pipeline"),
        layout: Some(&pl),
        vertex: wgpu::VertexState {
            module: &shader,
            entry_point: Some("vs_main"),
            compilation_options: Default::default(),
            buffers: &[vlayout],
        },
        primitive: wgpu::PrimitiveState {
            topology: wgpu::PrimitiveTopology::TriangleList,
            strip_index_format: None,
            front_face: wgpu::FrontFace::Ccw,
            cull_mode: None,
            unclipped_depth: false,
            polygon_mode: wgpu::PolygonMode::Fill,
            conservative: false,
        },
        depth_stencil: Some(wgpu::DepthStencilState {
            format: wgpu::TextureFormat::Depth32Float,
            depth_write_enabled: true,
            depth_compare: wgpu::CompareFunction::LessEqual,
            stencil: wgpu::StencilState::default(),
            bias: wgpu::DepthBiasState::default(),
        }),
        multisample: wgpu::MultisampleState::default(),
        fragment: Some(wgpu::FragmentState {
            module: &shader,
            entry_point: Some("fs_main"),
            compilation_options: Default::default(),
            targets: &[Some(wgpu::ColorTargetState {
                format: wgpu::TextureFormat::Rgba8Unorm,
                blend: Some(wgpu::BlendState::ALPHA_BLENDING),
                write_mask: wgpu::ColorWrites::ALL,
            })],
        }),
        multiview: None,
        cache: None,
    });
    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("tri_enc") });
    {
        let mut rp = enc.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("tri_pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: &color_view,
                resolve_target: None,
                ops: wgpu::Operations {
                    load: wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT),
                    store: wgpu::StoreOp::Store,
                },
            })],
            depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                view: &depth_view,
                depth_ops: Some(wgpu::Operations { load: wgpu::LoadOp::Clear(1.0), store: wgpu::StoreOp::Store }),
                stencil_ops: None,
            }),
            timestamp_writes: None,
            occlusion_query_set: None,
        });
        rp.set_pipeline(&pipeline);
        rp.set_vertex_buffer(0, vbuf.slice(..));
        rp.set_index_buffer(ibuf.slice(..), wgpu::IndexFormat::Uint32);
        rp.draw_indexed(0..n_indices as u32, 0, 0..1);
    }
    let row_bytes = (w as usize) * 4;
    let padded = ((row_bytes + 255) / 256) * 256;
    let readback = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("tri_readback"),
        size: (padded * h as usize) as u64,
        usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
        mapped_at_creation: false,
    });
    enc.copy_texture_to_buffer(
        wgpu::TexelCopyTextureInfo {
            texture: &color_tex,
            mip_level: 0,
            origin: wgpu::Origin3d::ZERO,
            aspect: wgpu::TextureAspect::All,
        },
        wgpu::TexelCopyBufferInfo {
            buffer: &readback,
            layout: wgpu::TexelCopyBufferLayout {
                offset: 0,
                bytes_per_row: Some(padded as u32),
                rows_per_image: Some(h),
            },
        },
        wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
    );
    queue.submit(Some(enc.finish()));
    let slice = readback.slice(..);
    let (tx, rx) = mpsc::channel();
    slice.map_async(wgpu::MapMode::Read, move |r| {
        let _ = tx.send(r);
    });
    let _ = device.poll(wgpu::Maintain::Wait);
    match rx.recv() {
        Ok(Ok(())) => {}
        _ => return Err("triangle readback map failed".to_string()),
    }
    let mapped = slice.get_mapped_range();
    let mut out = vec![0u8; row_bytes * h as usize];
    for y in 0..h as usize {
        let src0 = y * padded;
        let dst0 = y * row_bytes;
        out[dst0..dst0 + row_bytes].copy_from_slice(&mapped[src0..src0 + row_bytes]);
    }
    drop(mapped);
    readback.unmap();
    Ok(out)
}

// ---------------------------------------------------------------------------
// C ABI
// ---------------------------------------------------------------------------

fn ffi_guard<F: FnOnce() -> i32>(f: F) -> i32 {
    match std::panic::catch_unwind(std::panic::AssertUnwindSafe(f)) {
        Ok(v) => v,
        Err(_) => -99,
    }
}

fn valid_dims(w: i32, h: i32) -> Option<(u32, u32)> {
    if w <= 0 || h <= 0 { return None; }
    let (wu, hu) = (w as u32, h as u32);
    if (wu as u64) * (hu as u64) > MAX_PIXELS { return None; }
    Some((wu, hu))
}

#[no_mangle]
pub extern "C" fn rr_gpu_init() -> i32 {
    ffi_guard(|| match init_gpu() {
        Ok(()) => 1,
        Err(e) => {
            eprintln!("rr_gpu_init failed: {e}");
            0
        }
    })
}

fn write_cstr(s: &str, out: *mut u8, cap: usize) -> i32 {
    if out.is_null() || cap == 0 { return -1; }
    let bytes = s.as_bytes();
    let n = bytes.len().min(cap - 1);
    unsafe {
        std::ptr::copy_nonoverlapping(bytes.as_ptr(), out, n);
        *out.add(n) = 0;
    }
    n as i32
}

#[no_mangle]
pub extern "C" fn rr_gpu_device_name(out: *mut u8, cap: usize) -> i32 {
    ffi_guard(|| match get_gpu() {
        Ok((_d, _q, info)) => write_cstr(&info.name, out, cap),
        Err(_) => -1,
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_info_json(out: *mut u8, cap: usize) -> i32 {
    ffi_guard(|| match gpu_info_json() {
        Ok(s) => write_cstr(&s, out, cap),
        Err(_) => -1,
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_linear_gradient(
    w: i32, h: i32, x0: f32, y0: f32, x1: f32, y1: f32,
    c0: u32, c1: u32, out: *mut u8,
) -> i32 {
    ffi_guard(|| {
        let (wu, hu) = match valid_dims(w, h) { Some(v) => v, None => return -1 };
        if out.is_null() { return -1; }
        let unpack = |c: u32| -> [f32; 4] {
            [((c >> 24) & 255) as f32 / 255.0, ((c >> 16) & 255) as f32 / 255.0,
             ((c >> 8) & 255) as f32 / 255.0, (c & 255) as f32 / 255.0]
        };
        match gpu_linear_gradient(wu, hu, x0, y0, x1, y1, unpack(c0), unpack(c1)) {
            Ok(bytes) => {
                let n = (wu as usize) * (hu as usize) * 4;
                unsafe { std::ptr::copy_nonoverlapping(bytes.as_ptr(), out, n); }
                0
            }
            Err(e) => { eprintln!("rr_gpu_linear_gradient: {e}"); -2 }
        }
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_blur_rgba(
    w: i32, h: i32, sigma: f32, inp: *const u8, out: *mut u8,
) -> i32 {
    ffi_guard(|| {
        let (wu, hu) = match valid_dims(w, h) { Some(v) => v, None => return -1 };
        if inp.is_null() || out.is_null() { return -1; }
        let n = (wu as usize) * (hu as usize) * 4;
        let input = unsafe { std::slice::from_raw_parts(inp, n) };
        match gpu_blur_rgba(wu, hu, sigma, input) {
            Ok(bytes) => {
                unsafe { std::ptr::copy_nonoverlapping(bytes.as_ptr(), out, n); }
                0
            }
            Err(e) => { eprintln!("rr_gpu_blur_rgba: {e}"); -2 }
        }
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_swirl_plasma(w: i32, h: i32, time: f32, out: *mut u8) -> i32 {
    ffi_guard(|| {
        let (wu, hu) = match valid_dims(w, h) { Some(v) => v, None => return -1 };
        if out.is_null() { return -1; }
        match gpu_swirl_plasma(wu, hu, time) {
            Ok(bytes) => {
                let n = (wu as usize) * (hu as usize) * 4;
                unsafe { std::ptr::copy_nonoverlapping(bytes.as_ptr(), out, n); }
                0
            }
            Err(e) => { eprintln!("rr_gpu_swirl_plasma: {e}"); -2 }
        }
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_draw_tris(
    w: i32, h: i32,
    verts: *const f32, n_verts: i32,
    indices: *const u32, n_indices: i32,
    out: *mut u8,
) -> i32 {
    ffi_guard(|| {
        let (wu, hu) = match valid_dims(w, h) { Some(v) => v, None => return -1 };
        if out.is_null() || n_verts <= 0 || n_indices < 0 {
            return -1;
        }
        if n_verts > 1_000_000 || n_indices > 3_000_000 {
            return -1;
        }
        if n_indices > 0 && (indices.is_null() || verts.is_null()) { return -1; }
        if n_indices % 3 != 0 { return -1; }
        let vslice = if n_indices > 0 {
            unsafe { std::slice::from_raw_parts(verts, (n_verts as usize) * 7) }
        } else { &[] };
        let islice = if n_indices > 0 {
            unsafe { std::slice::from_raw_parts(indices, n_indices as usize) }
        } else { &[] };
        match gpu_draw_tris(wu, hu, vslice, n_verts as usize, islice, n_indices as usize) {
            Ok(bytes) => {
                let n = (wu as usize) * (hu as usize) * 4;
                unsafe { std::ptr::copy_nonoverlapping(bytes.as_ptr(), out, n); }
                0
            }
            Err(e) => { eprintln!("rr_gpu_draw_tris: {e}"); -2 }
        }
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_cinema_validate(out: *mut u8, cap: usize) -> i32 {
    ffi_guard(|| match cinema::validate_cinema_shaders() {
        Ok(s) => {
            if out.is_null() || cap == 0 {
                1
            } else {
                write_cstr(&s, out, cap)
            }
        }
        Err(e) => {
            eprintln!("rr_gpu_cinema_validate: {e}");
            -1
        }
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_cinema_render_json(
    json_ptr: *const u8,
    json_len: usize,
    out_rgba: *mut u8,
    out_cap: usize,
) -> i32 {
    ffi_guard(|| {
        if json_ptr.is_null() || json_len == 0 || out_rgba.is_null() {
            return -1;
        }
        let slice = unsafe { std::slice::from_raw_parts(json_ptr, json_len) };
        let json_str = match std::str::from_utf8(slice) {
            Ok(s) => s,
            Err(_) => return -1,
        };
        match cinema::render_cinema_json(json_str) {
            Ok((_w, _h, bytes)) => {
                if bytes.len() > out_cap {
                    return -3;
                }
                unsafe {
                    std::ptr::copy_nonoverlapping(bytes.as_ptr(), out_rgba, bytes.len());
                }
                0
            }
            Err(e) => {
                eprintln!("rr_gpu_cinema_render_json: {e}");
                -2
            }
        }
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_ui_validate(out: *mut u8, cap: usize) -> i32 {
    ffi_guard(|| match ui_gpu::validate_ui_shaders() {
        Ok(s) => {
            if out.is_null() || cap == 0 {
                1
            } else {
                write_cstr(&s, out, cap)
            }
        }
        Err(e) => {
            eprintln!("rr_gpu_ui_validate: {e}");
            -1
        }
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_ui_render_frame(
    w: i32,
    h: i32,
    bg_mode: u32,
    bg_c0_rgba: u32,
    bg_c1_rgba: u32,
    prims_ptr: *const ui_gpu::UiPrim,
    prim_count: u32,
    atlas_ptr: *const u32,
    atlas_len: u32,
    out_rgba: *mut u8,
    out_cap: usize,
) -> i32 {
    ffi_guard(|| {
        let (wu, hu) = match valid_dims(w, h) {
            Some(v) => v,
            None => return -1,
        };
        if out_rgba.is_null() {
            return -1;
        }
        if prim_count > 1_000_000 || atlas_len > 64_000_000 {
            return -1;
        }
        if prim_count > 0 && prims_ptr.is_null() {
            return -1;
        }
        if atlas_len > 0 && atlas_ptr.is_null() {
            return -1;
        }
        let prims = if prim_count > 0 {
            unsafe { std::slice::from_raw_parts(prims_ptr, prim_count as usize) }
        } else {
            &[]
        };
        let atlas = if atlas_len > 0 {
            unsafe { std::slice::from_raw_parts(atlas_ptr, atlas_len as usize) }
        } else {
            &[]
        };
        match ui_gpu::render_ui_frame(wu, hu, bg_mode, bg_c0_rgba, bg_c1_rgba, prims, atlas) {
            Ok(bytes) => {
                if bytes.len() > out_cap {
                    return -3;
                }
                unsafe {
                    std::ptr::copy_nonoverlapping(bytes.as_ptr(), out_rgba, bytes.len());
                }
                0
            }
            Err(e) => {
                eprintln!("rr_gpu_ui_render_frame: {e}");
                -2
            }
        }
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_decode_qoi(
    data_ptr: *const u8,
    data_len: usize,
    out_w: *mut u32,
    out_h: *mut u32,
    out_rgba: *mut u8,
    out_cap: usize,
) -> i32 {
    ffi_guard(|| {
        if data_ptr.is_null() || data_len < 22 || out_w.is_null() || out_h.is_null() {
            return -1;
        }
        let data = unsafe { std::slice::from_raw_parts(data_ptr, data_len) };
        if &data[0..4] != b"qoif" {
            return -1;
        }
        let w = u32::from_be_bytes([data[4], data[5], data[6], data[7]]);
        let h = u32::from_be_bytes([data[8], data[9], data[10], data[11]]);
        if w == 0 || h == 0 || (w as u64) * (h as u64) > MAX_PIXELS {
            return -1;
        }
        unsafe {
            *out_w = w;
            *out_h = h;
        }
        if out_rgba.is_null() {
            return 0;
        }
        let total = (w as usize) * (h as usize);
        let need = total * 4;
        if out_cap < need {
            return -3;
        }
        let out = unsafe { std::slice::from_raw_parts_mut(out_rgba, need) };
        let mut index = [[0u8; 4]; 64];
        let mut px = [0u8, 0u8, 0u8, 255u8];
        let mut run: u8 = 0;
        let mut p: usize = 14;
        let chunks_end = data_len - 8;
        let mut pos: usize = 0;
        for _ in 0..total {
            if run > 0 {
                run -= 1;
            } else if p < chunks_end {
                let b1 = data[p];
                p += 1;
                if b1 == 0xFE && p + 3 <= data_len {
                    px[0] = data[p];
                    px[1] = data[p + 1];
                    px[2] = data[p + 2];
                    p += 3;
                } else if b1 == 0xFF && p + 4 <= data_len {
                    px[0] = data[p];
                    px[1] = data[p + 1];
                    px[2] = data[p + 2];
                    px[3] = data[p + 3];
                    p += 4;
                } else {
                    match b1 & 0xC0 {
                        0x00 => {
                            px = index[(b1 & 0x3F) as usize];
                        }
                        0x40 => {
                            px[0] = px[0].wrapping_add(((b1 >> 4) & 0x03).wrapping_sub(2));
                            px[1] = px[1].wrapping_add(((b1 >> 2) & 0x03).wrapping_sub(2));
                            px[2] = px[2].wrapping_add((b1 & 0x03).wrapping_sub(2));
                        }
                        0x80 => {
                            if p < data_len {
                                let b2 = data[p];
                                p += 1;
                                let vg = (b1 & 0x3F).wrapping_sub(32);
                                px[0] = px[0]
                                    .wrapping_add(vg.wrapping_sub(8).wrapping_add((b2 >> 4) & 0x0F));
                                px[1] = px[1].wrapping_add(vg);
                                px[2] = px[2]
                                    .wrapping_add(vg.wrapping_sub(8).wrapping_add(b2 & 0x0F));
                            }
                        }
                        _ => {
                            run = b1 & 0x3F;
                        }
                    }
                }
                let hidx = ((px[0] as usize) * 3
                    + (px[1] as usize) * 5
                    + (px[2] as usize) * 7
                    + (px[3] as usize) * 11)
                    & 63;
                index[hidx] = px;
            }
            out[pos] = px[0];
            out[pos + 1] = px[1];
            out[pos + 2] = px[2];
            out[pos + 3] = px[3];
            pos += 4;
        }
        0
    })
}

#[no_mangle]
pub extern "C" fn rr_gpu_shutdown() {
    cinema::clear_cinema_cache();
    ui_gpu::clear_ui_cache();
    if let Ok(mut guard) = slot().lock() {
        *guard = None;
    }
}

pub fn self_test() -> Result<String, String> {
    init_gpu()?;
    let info = gpu_info_json()?;
    let bytes = gpu_linear_gradient(32, 16, 0.0, 8.0, 32.0, 8.0, [1.0, 0.0, 0.0, 1.0], [0.0, 0.0, 1.0, 1.0])?;
    let nonzero = bytes.iter().any(|&b| b != 0);
    if !nonzero { return Err("gradient selftest returned all zeros".to_string()); }
    let blur = gpu_blur_rgba(16, 16, 2.0, &vec![255u8; 16 * 16 * 4])?;
    if blur.iter().all(|&b| b == 0) { return Err("blur selftest returned zeros".to_string()); }
    Ok(format!("{{\"ok\":true,\"adapter\":{}}}", info))
}
