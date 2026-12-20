use std::io::Write;
use std::process::exit;

fn main() {
    let args: Vec<String> = std::env::args().collect();
    match rr_wgpu::init_gpu() {
        Ok(()) => {}
        Err(e) => {
            eprintln!("rr_wgpu_cli: init failed: {e}");
            exit(1);
        }
    }
    if args.iter().any(|a| a == "--selftest") {
        match rr_wgpu::self_test() {
            Ok(s) => println!("{s}"),
            Err(e) => {
                eprintln!("rr_wgpu_cli: selftest failed: {e}");
                exit(1);
            }
        }
        return;
    }
    if args.iter().any(|a| a == "--cinema-validate") {
        match rr_wgpu::cinema::validate_cinema_shaders() {
            Ok(s) => println!("{s}"),
            Err(e) => {
                eprintln!("rr_wgpu_cli: cinema-validate failed: {e}");
                exit(1);
            }
        }
        return;
    }
    if args.iter().any(|a| a == "--ui-validate") {
        match rr_wgpu::ui_gpu::validate_ui_shaders() {
            Ok(s) => println!("{s}"),
            Err(e) => {
                eprintln!("rr_wgpu_cli: ui-validate failed: {e}");
                exit(1);
            }
        }
        return;
    }
    if let Some(pos) = args.iter().position(|a| a == "--cinema-json") {
        let json_path = match args.get(pos + 1) {
            Some(p) => p,
            None => {
                eprintln!("rr_wgpu_cli: --cinema-json requires a file path");
                exit(2);
            }
        };
        let json_str = match std::fs::read_to_string(json_path) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("rr_wgpu_cli: failed reading {json_path}: {e}");
                exit(1);
            }
        };
        let t0 = std::time::Instant::now();
        let (w, h, rgba) = match rr_wgpu::cinema::render_cinema_json(&json_str) {
            Ok(v) => v,
            Err(e) => {
                eprintln!("rr_wgpu_cli: cinema render failed: {e}");
                exit(1);
            }
        };
        let ms = t0.elapsed().as_secs_f64() * 1000.0;
        if let Some(opos) = args.iter().position(|a| a == "--out-raw") {
            let out_path = match args.get(opos + 1) {
                Some(p) => p,
                None => {
                    eprintln!("rr_wgpu_cli: --out-raw requires a file path");
                    exit(2);
                }
            };
            if out_path == "-" {
                if let Err(e) = std::io::stdout().write_all(&rgba) {
                    eprintln!("rr_wgpu_cli: stdout write failed: {e}");
                    exit(1);
                }
                return;
            }
            if let Err(e) = std::fs::write(out_path, &rgba) {
                eprintln!("rr_wgpu_cli: failed writing {out_path}: {e}");
                exit(1);
            }
        }
        println!("{{\"ok\":true,\"width\":{w},\"height\":{h},\"bytes\":{},\"ms\":{ms:.2}}}", rgba.len());
        return;
    }
    match rr_wgpu::gpu_info_json() {
        Ok(s) => println!("{s}"),
        Err(e) => {
            eprintln!("rr_wgpu_cli: info failed: {e}");
            exit(1);
        }
    }
}
