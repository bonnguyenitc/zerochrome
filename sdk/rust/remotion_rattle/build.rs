fn main() {
    let lib_dir = std::env::var("REMOTION_RATTLE_LIB_DIR")
        .unwrap_or_else(|_| "/home/antigravity/remotion-rattle/build/lib".to_string());
    println!("cargo:rustc-link-search=native={}", lib_dir);
    println!("cargo:rustc-link-lib=dylib=remotion_rattle");
    // Allow running tests/examples without manually exporting LD_LIBRARY_PATH.
    println!("cargo:rustc-link-arg=-Wl,-rpath,{}", lib_dir);
    println!("cargo:rerun-if-env-changed=REMOTION_RATTLE_LIB_DIR");
    println!("cargo:rerun-if-changed={}/libremotion_rattle.so", lib_dir);
}
