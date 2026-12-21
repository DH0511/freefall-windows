//! Give the Windows client the same icon and version metadata as the installer.

use std::env;
use std::path::{Path, PathBuf};
use std::process::Command;

fn find_rc() -> Option<PathBuf> {
    if let Ok(path) = env::var("RC") {
        let path = PathBuf::from(path);
        if path.is_file() {
            return Some(path);
        }
    }
    // In a developer prompt or on CI this is already on PATH.
    if Command::new("rc.exe").arg("/?").output().is_ok() {
        return Some(PathBuf::from("rc.exe"));
    }
    // cargo launched from a normal terminal does not inherit the SDK PATH.
    let root = env::var("WindowsSdkDir")
        .map(|p| PathBuf::from(p).join("bin"))
        .unwrap_or_else(|_| PathBuf::from(r"C:\Program Files (x86)\Windows Kits\10\bin"));
    let arch = match env::var("CARGO_CFG_TARGET_ARCH").as_deref() {
        Ok("aarch64") => "arm64",
        Ok("x86") => "x86",
        _ => "x64",
    };
    let mut versions: Vec<_> = std::fs::read_dir(root)
        .ok()?
        .filter_map(|entry| entry.ok())
        .map(|entry| entry.path())
        .filter(|dir| dir.join(arch).join("rc.exe").is_file())
        .collect();
    versions.sort();
    versions.pop().map(|dir| dir.join(arch).join("rc.exe"))
}

fn main() {
    println!("cargo:rerun-if-changed=freefall.rc");
    println!("cargo:rerun-if-changed=packaging/freefall.ico");
    println!("cargo:rerun-if-changed=build.rs");
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").expect("cargo sets OUT_DIR"));
    let resource = out.join("freefall.res");
    let rc = find_rc().expect("Windows SDK rc.exe not found; set RC to its full path");
    let status = Command::new(&rc)
        .args(["/nologo", "/fo"])
        .arg(&resource)
        .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join("freefall.rc"))
        .status()
        .expect("could not start the Windows SDK resource compiler");
    assert!(status.success(), "rc.exe failed for freefall.rc");
    println!("cargo:rustc-link-arg-bins={}", resource.display());
}
