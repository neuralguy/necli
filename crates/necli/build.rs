//! Rebuild a deterministic runtime resource index and static log routing table.
//! Source directories only: never copy logs, workspace state or user configs.
use std::{
    collections::BTreeSet,
    env, fs, io,
    path::{Path, PathBuf},
};

fn visit(
    dir: &Path,
    assets: &mut BTreeSet<String>,
    packages: &mut BTreeSet<String>,
) -> io::Result<()> {
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let path = entry.path();
        let kind = entry.file_type()?;
        if entry.file_name().to_string_lossy().starts_with('.') {
            continue;
        }
        let relative = path
            .strip_prefix("src")
            .unwrap()
            .to_string_lossy()
            .replace('\\', "/");
        if kind.is_dir() {
            if path.join("mod.rs").is_file() {
                packages.insert(format!("necli/{relative}"));
            }
            visit(&path, assets, packages)?;
        } else if kind.is_file() && relative.starts_with("resources/bundle/") {
            if matches!(
                path.extension().and_then(|x| x.to_str()),
                Some("md" | "toml" | "json" | "rs")
            ) {
                assets.insert(relative);
            }
        }
    }
    Ok(())
}

fn write_if_changed(path: PathBuf, contents: &str) -> io::Result<()> {
    if fs::read_to_string(&path).as_deref().ok() != Some(contents) {
        fs::write(path, contents)?;
    }
    Ok(())
}

fn main() -> io::Result<()> {
    println!("cargo:rerun-if-changed=src");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let mut assets = BTreeSet::new();
    let mut packages = BTreeSet::from(["necli".to_owned()]);
    visit(Path::new("src"), &mut assets, &mut packages)?;
    let mut bundle = String::from("const PACKAGED_RESOURCES: &[(&str, &[u8])] = &[\n");
    for relative in assets {
        bundle.push_str(&format!(
            "    ({:?}, include_bytes!(concat!(env!(\"CARGO_MANIFEST_DIR\"), {:?}))),\n",
            format!("necli/{relative}"),
            format!("/src/{relative}")
        ));
    }
    bundle.push_str("];\n");
    write_if_changed(out.join("necli_bundle.rs"), &bundle)?;
    let list: Vec<_> = packages.into_iter().collect();
    write_if_changed(out.join("necli_log_packages.rs"), &format!("&{list:#?}\n"))
}
