//! Rust SDK for the native `remotion-rattle` video engine.
//!
//! Pure `std` (zero external crates) — links against `libremotion_rattle.so`
//! for in-process still rendering and spawns the native ELF + `ffmpeg` pipes
//! for video rendering.

use std::ffi::{CStr, CString};
use std::io::{Read, Write};
use std::os::raw::{c_char, c_int, c_void};
use std::path::Path;
use std::process::{Command, Stdio};
use std::thread::JoinHandle;

const DEFAULT_BINARY: &str = "/home/antigravity/remotion-rattle/build/remotion-rattle";
const DEFAULT_CRF: u32 = 18;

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
    fn rr_encode_png_rgb24(
        rgb24: *const u8,
        width: u32,
        height: u32,
        out_png: *mut *mut u8,
        out_png_len: *mut usize,
        err_buf: *mut c_char,
        err_cap: usize,
    ) -> c_int;
}

/// Returns the bridge library version string.
pub fn version() -> String {
    unsafe {
        let p = rr_version();
        if p.is_null() {
            return "unknown".to_string();
        }
        CStr::from_ptr(p).to_string_lossy().into_owned()
    }
}

fn cstring(s: &str, what: &str) -> Result<CString, String> {
    CString::new(s).map_err(|_| format!("{} contains an embedded NUL byte", what))
}

fn take_c_buffer(ptr: *mut u8, len: usize) -> Vec<u8> {
    if ptr.is_null() || len == 0 {
        if !ptr.is_null() {
            unsafe { rr_free(ptr as *mut c_void) };
        }
        return Vec::new();
    }
    let out = unsafe { std::slice::from_raw_parts(ptr, len).to_vec() };
    unsafe { rr_free(ptr as *mut c_void) };
    out
}

/// Render a single frame to PNG bytes via the C bridge.
pub fn render_still(scene: &str, frame: u32, asset_root: Option<&str>) -> Result<Vec<u8>, String> {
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
        let msg = unsafe { CStr::from_ptr(err.as_ptr() as *const c_char) }
            .to_string_lossy()
            .into_owned();
        if !out_png.is_null() {
            unsafe { rr_free(out_png as *mut c_void) };
        }
        return Err(if msg.is_empty() {
            format!("render_still failed with code {}", rc)
        } else {
            msg
        });
    }
    Ok(take_c_buffer(out_png, out_len))
}

/// Render a single frame to PNG bytes and return `(png, width, height)`.
pub fn render_still_with_dims(
    scene: &str,
    frame: u32,
    asset_root: Option<&str>,
) -> Result<(Vec<u8>, u32, u32), String> {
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
        let msg = unsafe { CStr::from_ptr(err.as_ptr() as *const c_char) }
            .to_string_lossy()
            .into_owned();
        if !out_png.is_null() {
            unsafe { rr_free(out_png as *mut c_void) };
        }
        return Err(if msg.is_empty() {
            format!("render_still failed with code {}", rc)
        } else {
            msg
        });
    }
    Ok((take_c_buffer(out_png, out_len), out_w, out_h))
}

/// Render a single frame as PNG and write it to `out`.
pub fn render_still_file(
    scene: &str,
    frame: u32,
    asset_root: Option<&str>,
    out: &Path,
) -> Result<(), String> {
    let png = render_still(scene, frame, asset_root)?;
    if let Some(parent) = out.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent).map_err(|e| format!("create_dir_all failed: {}", e))?;
        }
    }
    std::fs::write(out, &png).map_err(|e| format!("writing {} failed: {}", out.display(), e))
}

/// Encode raw RGB24 bytes into PNG bytes via the C bridge.
pub fn encode_png(rgb24: &[u8], width: u32, height: u32) -> Result<Vec<u8>, String> {
    let expected = (width as usize)
        .checked_mul(height as usize)
        .and_then(|p| p.checked_mul(3))
        .ok_or_else(|| "dimensions overflow".to_string())?;
    if rgb24.len() < expected {
        return Err(format!(
            "RGB buffer too small: need {} bytes, got {}",
            expected,
            rgb24.len()
        ));
    }
    let mut out_png: *mut u8 = std::ptr::null_mut();
    let mut out_len: usize = 0;
    let mut err = [0i8; 4096];
    let rc = unsafe {
        rr_encode_png_rgb24(
            rgb24.as_ptr(),
            width,
            height,
            &mut out_png,
            &mut out_len,
            err.as_mut_ptr() as *mut c_char,
            err.len(),
        )
    };
    if rc != 0 {
        let msg = unsafe { CStr::from_ptr(err.as_ptr() as *const c_char) }
            .to_string_lossy()
            .into_owned();
        if !out_png.is_null() {
            unsafe { rr_free(out_png as *mut c_void) };
        }
        return Err(if msg.is_empty() {
            format!("encode_png failed with code {}", rc)
        } else {
            msg
        });
    }
    Ok(take_c_buffer(out_png, out_len))
}

fn engine_binary() -> String {
    std::env::var("REMOTION_RATTLE_BIN").unwrap_or_else(|_| DEFAULT_BINARY.to_string())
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

/// Render a `.rscene` scene to video (H.264 MP4) via streaming pipes:
/// engine stdout (RGB24) -> ffmpeg stdin.  No raw temp files are written.
pub fn render_media(scene: &str, out: &Path) -> Result<(), String> {
    render_media_with_asset_root(scene, out, None)
}

/// Like [`render_media`], with an optional engine `--asset-root` directory.
pub fn render_media_with_asset_root(
    scene: &str,
    out: &Path,
    asset_root: Option<&str>,
) -> Result<(), String> {
    let (w, h, fps, dur) = parse_config(scene);
    if w == 0 || h == 0 || fps == 0 {
        return Err("invalid scene CONFIG dimensions".to_string());
    }
    if let Some(parent) = out.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)
                .map_err(|e| format!("create_dir_all failed: {}", e))?;
        }
    }
    let bin = engine_binary();
    let mut engine_cmd = Command::new(&bin);
    if let Some(root) = asset_root {
        engine_cmd.arg("--asset-root").arg(root);
    }
    let mut engine = engine_cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("failed to spawn {}: {}", bin, e))?;

    let input = build_scene_input(scene, 0, dur);
    {
        let mut stdin = engine.stdin.take().ok_or("engine stdin unavailable")?;
        let _ = stdin.write_all(&input);
        // stdin dropped here -> EOF
    }
    let engine_stdout = engine.stdout.take().ok_or("engine stdout unavailable")?;
    let engine_stderr = engine.stderr.take().ok_or("engine stderr unavailable")?;
    let engine_err_thread = drain_stderr(engine_stderr);

    let ff_args: Vec<String> = vec![
        "-nostdin".into(), "-y".into(), "-loglevel".into(), "error".into(),
        "-f".into(), "rawvideo".into(), "-pix_fmt".into(), "rgb24".into(),
        "-s".into(), format!("{}x{}", w, h),
        "-r".into(), fps.to_string(),
        "-i".into(), "pipe:0".into(),
        "-c:v".into(), "libx264".into(),
        "-preset".into(), "veryfast".into(),
        "-crf".into(), DEFAULT_CRF.to_string(),
        "-pix_fmt".into(), "yuv420p".into(),
        "-r".into(), fps.to_string(),
        "-frames:v".into(), dur.to_string(),
        "-an".into(),
        out.to_string_lossy().into_owned(),
    ];
    let mut ff = Command::new("ffmpeg")
        .args(&ff_args)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("failed to spawn ffmpeg: {}", e))?;
    let ff_stderr = ff.stderr.take().ok_or("ffmpeg stderr unavailable")?;
    let ff_err_thread = drain_stderr(ff_stderr);

    {
        let mut ff_stdin = ff.stdin.take().ok_or("ffmpeg stdin unavailable")?;
        let mut reader = engine_stdout;
        let mut buf = vec![0u8; 1 << 20];
        loop {
            let n = reader
                .read(&mut buf)
                .map_err(|e| format!("reading engine stdout failed: {}", e))?;
            if n == 0 {
                break;
            }
            if let Err(e) = ff_stdin.write_all(&buf[..n]) {
                // ffmpeg may exit early on error; its stderr has details.
                let _ = e;
                break;
            }
        }
    }

    let engine_status = engine
        .wait()
        .map_err(|e| format!("waiting for engine failed: {}", e))?;
    let engine_stderr_text = engine_err_thread.join().unwrap_or_default();
    if !engine_status.success() {
        let _ = ff.kill();
        let _ = ff.wait();
        let _ = ff_err_thread.join();
        return Err(format!(
            "renderer failed ({}): {}",
            engine_status,
            engine_stderr_text.trim()
        ));
    }
    let ff_status = ff
        .wait()
        .map_err(|e| format!("waiting for ffmpeg failed: {}", e))?;
    let ff_stderr_text = ff_err_thread.join().unwrap_or_default();
    if !ff_status.success() {
        return Err(format!(
            "ffmpeg failed ({}): {}",
            ff_status,
            ff_stderr_text.trim()
        ));
    }
    Ok(())
}
