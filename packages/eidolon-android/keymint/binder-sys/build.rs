//! Bindings to libbinder_ndk with its platform calls (addService and the
//! thread pool), which the NDK's own headers leave out: from the pinned
//! frameworks/native headers. AOSP's build.rs beside its sys crate makes the
//! NDK-only ones.
use std::{env, path::PathBuf};

fn main() {
    let here = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let native = here.join("../aosp/native/libs/binder");
    let mut b = bindgen::Builder::default()
        .header(native.join("rust/sys/BinderBindings.hpp").to_str().unwrap())
        .use_core()
        // libc's own type, as in AOSP: accessor.rs passes that one.
        .blocklist_type("sockaddr")
        .raw_line("use libc::sockaddr;")
        .clang_args(["-x", "c++", "-std=c++20", "-DANDROID_PLATFORM"])
        .clang_arg(format!("-I{}", here.join("include").display()))
        .clang_arg(format!("-I{}", native.join("ndk/include_platform").display()))
        .clang_arg(format!("-I{}", native.join("ndk/include_ndk").display()));
    if let Ok(sysroot) = env::var("EIDOLON_SYSROOT") {
        b = b.clang_arg(format!("--sysroot={sysroot}"));
    }
    // The flags AOSP's Soong build uses.
    let flags = std::fs::read_to_string(native.join("rust/libbinder_ndk_bindgen_flags.txt")).unwrap();
    for f in flags.lines().filter(|l| !l.is_empty()) {
        let (name, value) = f.split_once('=').unwrap();
        let value = value.trim_matches('"');
        b = match name {
            "--default-enum-style" => b.default_enum_style(bindgen::EnumVariation::Rust { non_exhaustive: true }),
            "--constified-enum" => b.constified_enum(value),
            "--allowlist-type" => b.allowlist_type(value),
            "--allowlist-function" => b.allowlist_function(value),
            "--blocklist-function" => b.blocklist_function(value),
            _ => panic!("unknown bindgen flag {f}"),
        };
    }
    let out = PathBuf::from(env::var("OUT_DIR").unwrap()).join("bindings.rs");
    b.generate().expect("bindgen").write_to_file(out).unwrap();
    println!("cargo::rerun-if-env-changed=EIDOLON_SYSROOT");
    println!("cargo::rustc-link-lib=binder_ndk");
}
