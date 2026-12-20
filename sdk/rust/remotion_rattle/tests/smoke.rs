use remotion_rattle::{render_media, render_still, render_still_file, render_still_with_dims, version};
use std::path::PathBuf;

const TINY_SCENE: &str = "CONFIG 96 64 30 8\nBG 0 8 12 24 44 60 80 120\nRECT 0 8 10 10 10 10 76 44 8 220 90 40 255 1\nCAPTION 0 8 \"HELLO RUST\"\n";

fn png_dims(png: &[u8]) -> (u32, u32) {
    assert!(png.len() > 24);
    assert_eq!(&png[..8], b"\x89PNG\r\n\x1a\n");
    let w = u32::from_be_bytes([png[16], png[17], png[18], png[19]]);
    let h = u32::from_be_bytes([png[20], png[21], png[22], png[23]]);
    (w, h)
}

fn tmp_path(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("remotion_rattle_rust_test_{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("create temp dir");
    dir.join(name)
}

#[test]
fn version_is_reported() {
    let v = version();
    assert!(v.contains("remotion-rattle-bridge"), "unexpected version: {}", v);
}

#[test]
fn render_still_returns_valid_png_with_exact_dims() {
    let png = render_still(TINY_SCENE, 0, None).expect("render_still");
    let (w, h) = png_dims(&png);
    assert_eq!((w, h), (96, 64));
    assert!(png.len() > 100);
    let non_blank = png.windows(3).any(|px| px != [0, 0, 0]);
    assert!(non_blank);
}

#[test]
fn render_still_with_dims_matches_config() {
    let (png, w, h) = render_still_with_dims(TINY_SCENE, 3, None).expect("render_still_with_dims");
    assert_eq!((w, h), (96, 64));
    let (pw, ph) = png_dims(&png);
    assert_eq!((pw, ph), (96, 64));
}

#[test]
fn render_still_file_writes_png() {
    let out = tmp_path("still.png");
    render_still_file(TINY_SCENE, 1, None, &out).expect("render_still_file");
    let bytes = std::fs::read(&out).expect("read png");
    let (w, h) = png_dims(&bytes);
    assert_eq!((w, h), (96, 64));
    let _ = std::fs::remove_file(&out);
}

#[test]
fn render_media_streams_to_mp4() {
    let out = tmp_path("video.mp4");
    render_media(TINY_SCENE, &out).expect("render_media");
    let meta = std::fs::metadata(&out).expect("mp4 metadata");
    assert!(meta.len() > 500, "mp4 suspiciously small: {} bytes", meta.len());
    let head = std::fs::read(&out).expect("read mp4");
    assert!(head.windows(4).any(|w| w == b"ftyp"), "mp4 missing ftyp box");
    let _ = std::fs::remove_file(&out);
}

#[test]
fn render_still_rejects_out_of_range_frame() {
    let err = render_still(TINY_SCENE, 999, None).expect_err("frame 999 must fail");
    assert!(err.contains("out of range"), "unexpected error: {}", err);
}
