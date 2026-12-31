use std::{fs, path::Path, process::Command};

fn main() {
    println!("cargo:rerun-if-changed=ui");
    println!("cargo:rerun-if-changed=icons");
    let out = std::env::var_os("OUT_DIR").unwrap();
    let dist = Path::new(&out).join("frontend");
    fs::create_dir_all(&dist).expect("Cannot create frontend output directory");
    for name in ["index.html", "mark.svg"] {
        fs::copy(Path::new("ui").join(name), dist.join(name)).expect("Cannot copy desktop assets");
    }
    let result = Command::new("deno")
        .args([
            "bundle",
            "--config",
            "ui/deno.json",
            "--frozen",
            "--platform",
            "browser",
            "--minify",
            "--quiet",
            "--code-splitting",
            "--outdir",
        ])
        .arg(&dist)
        .arg("ui/app.tsx")
        .status()
        .expect("Building the desktop interface requires Deno 2.7 or later");
    assert!(result.success(), "Desktop frontend build failed");
    let root = std::env::current_dir().unwrap();
    let mut config: serde_json::Value = std::env::var("TAURI_CONFIG")
        .map(|s| serde_json::from_str(&s).expect("Invalid TAURI_CONFIG"))
        .unwrap_or_default();
    config["build"]["frontendDist"] = serde_json::json!(dist);
    println!("cargo:rustc-env=TAURI_CONFIG={config}");
    fs::copy("Cargo.toml", Path::new(&out).join("Cargo.toml")).unwrap();
    std::env::set_current_dir(out).unwrap();
    let windows =
        tauri_build::WindowsAttributes::new().window_icon_path(root.join("icons/icon.ico"));
    let attributes = tauri_build::Attributes::new()
        .config_path(root.join("tauri.conf.json"))
        .windows_attributes(windows);
    tauri_build::try_build(attributes).expect("Desktop build configuration failed");
}
