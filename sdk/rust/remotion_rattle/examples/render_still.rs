use remotion_rattle::{render_still_file, version};
use std::path::PathBuf;

fn main() {
    let scene = "CONFIG 320 180 30 4\nBG 0 4 16 24 48 80 120 180\nRECT 0 4 20 20 20 20 280 140 16 124 58 237 255 1\nTEXT 0 4 160 96 96 2 255 255 255 1 \"RATTLE RUST\"\n";
    let out = std::env::args()
        .nth(1)
        .map(PathBuf::from)
        .unwrap_or_else(|| std::env::temp_dir().join("remotion_rattle_example.png"));
    render_still_file(scene, 0, None, &out).expect("render still");
    println!("{} -> {} ({} bytes)", version(), out.display(), std::fs::metadata(&out).map(|m| m.len()).unwrap_or(0));
}
