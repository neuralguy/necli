use std::{env, fs, io, path::Path};

fn collect(dir: &Path, assets: &mut Vec<String>) -> io::Result<()> {
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let path = entry.path();
        let kind = entry.file_type()?;
        if entry.file_name().to_string_lossy().starts_with('.') {
            continue;
        }
        if kind.is_dir() {
            collect(&path, assets)?;
        } else if kind.is_file()
            && matches!(
                path.extension().and_then(|x| x.to_str()),
                Some("md" | "toml" | "json" | "rs")
            )
        {
            assets.push(
                path.strip_prefix("src/bundle")
                    .unwrap()
                    .to_string_lossy()
                    .replace('\\', "/"),
            );
        }
    }
    Ok(())
}

fn main() -> io::Result<()> {
    println!("cargo:rerun-if-changed=src/bundle");
    let mut assets = Vec::new();
    collect(Path::new("src/bundle"), &mut assets)?;
    assets.sort();
    let mut bundle = String::from("pub const PACKAGED_RESOURCES: &[(&str, &[u8])] = &[\n");
    for path in assets {
        bundle.push_str(&format!(
            "    ({:?}, include_bytes!(concat!(env!(\"CARGO_MANIFEST_DIR\"), {:?}))),\n",
            format!("necli/resources/bundle/{path}"),
            format!("/src/bundle/{path}")
        ));
    }
    bundle.push_str("];\n");
    fs::write(
        Path::new(&env::var_os("OUT_DIR").unwrap()).join("necli_bundle.rs"),
        bundle,
    )
}
