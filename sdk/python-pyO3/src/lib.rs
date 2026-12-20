//! PyO3 native extension for `remotion-rattle` (abi3-py39 stable ABI).
//!
//! Calls the C-ABI bridge (`libremotion_rattle.so`) directly for zero-subprocess
//! still rendering, and streams frames through the native ELF + ffmpeg for
//! video rendering.

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::ffi::{CStr, CString};
use std::io::{Read, Write};
use std::os::raw::{c_char, c_int, c_void};
use std::path::Path;
use std::process::{Command, Stdio};
use std::thread::JoinHandle;

const DEFAULT_ELF: &str = "/home/antigravity/remotion-rattle/build/remotion-rattle";

extern "C" {
    fn rr_version() -> *const c_char;
    fn rr_free(ptr: *mut c_void);
    fn rr_render_still_png(
        scene_utf8: *const c_char,
        scene_len: usize,
        asset_root_or_null: *const c_char,
        frame: u32,
        out_png: *mut *mut u8,
        out_png_len: *mut usize,
        out_w: *mut u32,
        out_h: *mut u32,
        err_buf: *mut c_char,
        err_cap: usize,
    ) -> c_int;
    fn rr_render_still_alloc(
        scene_utf8: *const c_char,
        scene_len: usize,
        asset_root_or_null: *const c_char,
        frame: u32,
        out_w: *mut u32,
        out_h: *mut u32,
        out_rgb24: *mut *mut u8,
        out_len: *mut usize,
        err_buf: *mut c_char,
        err_cap: usize,
    ) -> c_int;
}

/// Owned native buffer freed via `rr_free` on drop (panic/Err-safe).
struct CBuf {
    ptr: *mut u8,
    len: usize,
}

impl CBuf {
    fn from_raw(ptr: *mut u8, len: usize) -> Self {
        CBuf { ptr, len }
    }
    fn slice(&self) -> &[u8] {
        if self.ptr.is_null() || self.len == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(self.ptr, self.len) }
        }
    }
}

impl Drop for CBuf {
    fn drop(&mut self) {
        if !self.ptr.is_null() {
            unsafe { rr_free(self.ptr as *mut c_void) };
            self.ptr = std::ptr::null_mut();
            self.len = 0;
        }
    }
}

fn err_message(err: &[c_char; 8192], rc: i32) -> String {
    let msg = unsafe { CStr::from_ptr(err.as_ptr() as *const c_char) }
        .to_string_lossy()
        .into_owned();
    if msg.trim().is_empty() {
        format!("native bridge failed with error code {}", rc)
    } else {
        msg
    }
}

fn cstring(s: &str, what: &str) -> PyResult<CString> {
    CString::new(s).map_err(|_| PyValueError::new_err(format!("{} contains an embedded NUL byte", what)))
}

#[pyfunction]
fn version() -> String {
    unsafe {
        let p = rr_version();
        if p.is_null() {
            "unknown".to_string()
        } else {
            CStr::from_ptr(p).to_string_lossy().into_owned()
        }
    }
}

#[pyfunction]
#[pyo3(signature = (scene, frame=0, asset_root=None))]
fn render_still_png(
    py: Python<'_>,
    scene: &str,
    frame: u32,
    asset_root: Option<&str>,
) -> PyResult<Py<PyBytes>> {
    let scene_c = cstring(scene, "scene")?;
    let root_c = match asset_root {
        Some(r) => Some(cstring(r, "asset_root")?),
        None => None,
    };
    let mut out_png: *mut u8 = std::ptr::null_mut();
    let mut out_len: usize = 0;
    let mut out_w: u32 = 0;
    let mut out_h: u32 = 0;
    let mut err = [0i8; 8192];
    let rc = unsafe {
        rr_render_still_png(
            scene_c.as_ptr(),
            scene_c.as_bytes().len(),
            root_c.as_ref().map(|c| c.as_ptr()).unwrap_or(std::ptr::null()),
            frame,
            &mut out_png,
            &mut out_len,
            &mut out_w,
            &mut out_h,
            err.as_mut_ptr() as *mut c_char,
            err.len(),
        )
    };
    if rc != 0 {
        if !out_png.is_null() {
            unsafe { rr_free(out_png as *mut c_void) };
        }
        return Err(PyValueError::new_err(err_message(&err, rc)));
    }
    let buf = CBuf::from_raw(out_png, out_len);
    Ok(PyBytes::new_bound(py, buf.slice()).unbind())
}

#[pyfunction]
#[pyo3(signature = (scene, frame=0, asset_root=None))]
fn render_still_raw(
    py: Python<'_>,
    scene: &str,
    frame: u32,
    asset_root: Option<&str>,
) -> PyResult<(u32, u32, Py<PyBytes>)> {
    let scene_c = cstring(scene, "scene")?;
    let root_c = match asset_root {
        Some(r) => Some(cstring(r, "asset_root")?),
        None => None,
    };
    let mut out_ptr: *mut u8 = std::ptr::null_mut();
    let mut out_len: usize = 0;
    let mut out_w: u32 = 0;
    let mut out_h: u32 = 0;
    let mut err = [0i8; 8192];
    let rc = unsafe {
        rr_render_still_alloc(
            scene_c.as_ptr(),
            scene_c.as_bytes().len(),
            root_c.as_ref().map(|c| c.as_ptr()).unwrap_or(std::ptr::null()),
            frame,
            &mut out_w,
            &mut out_h,
            &mut out_ptr,
            &mut out_len,
            err.as_mut_ptr() as *mut c_char,
            err.len(),
        )
    };
    if rc != 0 {
        if !out_ptr.is_null() {
            unsafe { rr_free(out_ptr as *mut c_void) };
        }
        return Err(PyValueError::new_err(err_message(&err, rc)));
    }
    let buf = CBuf::from_raw(out_ptr, out_len);
    let bytes = PyBytes::new_bound(py, buf.slice()).unbind();
    Ok((out_w, out_h, bytes))
}

fn parse_config(scene: &str) -> (u32, u32, u32, u32) {
    let mut w = 640u32;
    let mut h = 360u32;
    let mut fps = 30u32;
    let mut dur = 120u32;
    for raw in scene.lines() {
        let line = raw.trim_start_matches([' ', '\t']);
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if !(line == "CONFIG" || line.starts_with("CONFIG ") || line.starts_with("CONFIG\t")) {
            continue;
        }
        let vals: Vec<&str> = line.split_whitespace().skip(1).take(4).collect();
        if vals.len() < 4 {
            continue;
        }
        let parsed: Option<Vec<i64>> = vals.iter().map(|v| v.parse::<i64>().ok()).collect();
        if let Some(nums) = parsed {
            if nums.iter().any(|&n| n < 1)
                || nums[0] > 2_147_483_647
                || nums[1] > 2_147_483_647
                || nums[2] > 1_000_000
                || nums[3] > 4_294_967_295
            {
                continue;
            }
            w = nums[0] as u32;
            h = nums[1] as u32;
            fps = nums[2] as u32;
            dur = nums[3] as u32;
        }
    }
    (w, h, fps, dur)
}

#[pyfunction]
fn get_compositions(py: Python<'_>, scene: &str) -> PyResult<Py<PyAny>> {
    let (w, h, fps, dur) = parse_config(scene);
    let list = PyList::empty_bound(py);
    let dict = PyDict::new_bound(py);
    dict.set_item("id", "main")?;
    dict.set_item("width", w)?;
    dict.set_item("height", h)?;
    dict.set_item("fps", fps)?;
    dict.set_item("durationInFrames", dur)?;
    list.append(dict)?;
    Ok(list.into_any().unbind())
}

fn is_dsl_detectable(scene: &str) -> bool {
    let s = scene.trim_start_matches([' ', '\t', '\r', '\n']);
    if s.is_empty() {
        return false;
    }
    if s.starts_with('#') {
        return true;
    }
    for kw in ["RSCENE", "RENDER", "CONFIG"] {
        if let Some(rest) = s.strip_prefix(kw) {
            if rest.is_empty() || rest.starts_with([' ', '\t', '\r', '\n']) {
                return true;
            }
        }
    }
    for pat in [
        "BG ", "GLOW ", "RECT ", "CIRCLE ", "STAR ", "RING ", "BAR ", "BLUR ", "IMG ",
        "MESH_BG ", "SPRITE ", "VTEXT ", "CAPTION ", "NOISE ",
    ] {
        if s.starts_with(pat) {
            return true;
        }
    }
    false
}

fn build_scene_input(scene: &str, start: u32, end: u32) -> Vec<u8> {
    let mut out = String::new();
    if !is_dsl_detectable(scene) {
        out.push_str("RSCENE\n");
    }
    out.push_str(scene);
    out.push_str(&format!("\nRENDER raw {} {}\n", start, end));
    out.into_bytes()
}

fn drain_stderr<R: Read + Send + 'static>(mut r: R) -> JoinHandle<String> {
    std::thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = r.read_to_end(&mut buf);
        String::from_utf8_lossy(&buf).into_owned()
    })
}

#[pyfunction]
#[pyo3(signature = (scene_or_path, out_path, codec="h264", frame_range=None, muted=false))]
fn render_media(
    scene_or_path: &str,
    out_path: &str,
    codec: &str,
    frame_range: Option<(u32, u32)>,
    muted: bool,
) -> PyResult<String> {
    let scene = if Path::new(scene_or_path).is_file() {
        std::fs::read_to_string(scene_or_path)
            .map_err(|e| PyRuntimeError::new_err(format!("failed reading {}: {}", scene_or_path, e)))?
    } else {
        scene_or_path.to_string()
    };
    let (w, h, fps, dur) = parse_config(&scene);
    let (start, end) = match frame_range {
        Some((s, e)) => {
            if s >= e || e > dur {
                return Err(PyValueError::new_err(format!(
                    "invalid frame_range ({}, {}) for duration {}",
                    s, e, dur
                )));
            }
            (s, e)
        }
        None => (0, dur),
    };
    let total = end - start;
    if let Some(parent) = Path::new(out_path).parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)
                .map_err(|e| PyRuntimeError::new_err(format!("create_dir_all failed: {}", e)))?;
        }
    }
    let bin = std::env::var("REMOTION_RATTLE_BIN").unwrap_or_else(|_| DEFAULT_ELF.to_string());
    let mut engine = Command::new(&bin)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| PyRuntimeError::new_err(format!("failed to spawn {}: {}", bin, e)))?;
    let input = build_scene_input(&scene, start, end);
    {
        let mut stdin = engine.stdin.take().ok_or_else(|| PyRuntimeError::new_err("engine stdin unavailable"))?;
        let _ = stdin.write_all(&input);
    }
    let engine_stdout = engine.stdout.take().ok_or_else(|| PyRuntimeError::new_err("engine stdout unavailable"))?;
    let engine_stderr = engine.stderr.take().ok_or_else(|| PyRuntimeError::new_err("engine stderr unavailable"))?;
    let engine_err_thread = drain_stderr(engine_stderr);

    let enc = match codec.to_lowercase().as_str() {
        "h264" => "libx264",
        "vp9" => "libvpx-vp9",
        "h265" | "hevc" => "libx265",
        other => return Err(PyValueError::new_err(format!("unsupported codec: {}", other))),
    };
    let mut ff_args: Vec<String> = vec![
        "-nostdin".into(), "-y".into(), "-loglevel".into(), "error".into(),
        "-f".into(), "rawvideo".into(), "-pix_fmt".into(), "rgb24".into(),
        "-s".into(), format!("{}x{}", w, h),
        "-r".into(), fps.to_string(),
        "-i".into(), "pipe:0".into(),
        "-c:v".into(), enc.into(),
        "-pix_fmt".into(), "yuv420p".into(),
        "-r".into(), fps.to_string(),
        "-frames:v".into(), total.to_string(),
    ];
    if !muted {
        ff_args.push("-an".into());
    } else {
        ff_args.push("-an".into());
    }
    ff_args.push(out_path.to_string());
    let mut ff = Command::new("ffmpeg")
        .args(&ff_args)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| PyRuntimeError::new_err(format!("failed to spawn ffmpeg: {}", e)))?;
    let ff_stderr = ff.stderr.take().ok_or_else(|| PyRuntimeError::new_err("ffmpeg stderr unavailable"))?;
    let ff_err_thread = drain_stderr(ff_stderr);
    {
        let mut ff_stdin = ff.stdin.take().ok_or_else(|| PyRuntimeError::new_err("ffmpeg stdin unavailable"))?;
        let mut reader = engine_stdout;
        let mut buf = vec![0u8; 1 << 20];
        loop {
            let n = reader
                .read(&mut buf)
                .map_err(|e| PyRuntimeError::new_err(format!("reading engine stdout failed: {}", e)))?;
            if n == 0 {
                break;
            }
            if ff_stdin.write_all(&buf[..n]).is_err() {
                break;
            }
        }
    }
    let engine_status = engine
        .wait()
        .map_err(|e| PyRuntimeError::new_err(format!("waiting for engine failed: {}", e)))?;
    let err_text = engine_err_thread.join().unwrap_or_default();
    if !engine_status.success() {
        let _ = ff.kill();
        let _ = ff.wait();
        let _ = ff_err_thread.join();
        return Err(PyRuntimeError::new_err(format!(
            "renderer failed ({}): {}",
            engine_status,
            err_text.trim()
        )));
    }
    let ff_status = ff
        .wait()
        .map_err(|e| PyRuntimeError::new_err(format!("waiting for ffmpeg failed: {}", e)))?;
    let ff_err_text = ff_err_thread.join().unwrap_or_default();
    if !ff_status.success() {
        return Err(PyRuntimeError::new_err(format!(
            "ffmpeg failed ({}): {}",
            ff_status,
            ff_err_text.trim()
        )));
    }
    Ok(out_path.to_string())
}

#[pymodule]
fn remotion_rattle_py(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_function(wrap_pyfunction!(render_still_png, m)?)?;
    m.add_function(wrap_pyfunction!(render_still_raw, m)?)?;
    m.add_function(wrap_pyfunction!(get_compositions, m)?)?;
    m.add_function(wrap_pyfunction!(render_media, m)?)?;
    m.add("__abi__", "abi3-py39")?;
    Ok(())
}
