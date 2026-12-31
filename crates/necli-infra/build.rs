use std::{collections::BTreeSet, env, fs, io, path::Path};

fn collect(dir: &Path, package: &str, packages: &mut BTreeSet<String>) -> io::Result<()> {
    packages.insert(package.to_owned());
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let child = entry.path();
        if entry.file_type()?.is_dir() && child.join("mod.rs").is_file() {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            collect(&child, &format!("{package}/{name}"), packages)?;
        }
    }
    Ok(())
}

fn main() -> io::Result<()> {
    let mut packages = BTreeSet::new();
    let roots = [
        ("necli", "necli"),
        ("necli_core", "necli/core"),
        ("necli_application", "necli/application"),
        ("necli_resources", "necli/resources"),
        ("necli_infra", "necli/infrastructure"),
        ("necli_providers", "necli/infrastructure/providers"),
        ("necli_documents", "necli/infrastructure/documents"),
        ("necli_tools", "necli/infrastructure"),
        ("necli_presentation", "necli/interfaces/shared"),
        ("necli_terminal", "necli/interfaces/cli"),
        ("necli_runtime", "necli/bootstrap"),
        ("necli_telegram", "necli/interfaces/telegram"),
        ("necli_telegram_bridge", "necli/interfaces/telegram"),
    ];
    for (name, package) in roots {
        let root = Path::new("..").join(name.replace('_', "-")).join("src");
        if root.is_dir() {
            collect(&root, package, &mut packages)?;
        }
    }
    println!("cargo:rerun-if-changed=build.rs");
    let out = Path::new(&env::var_os("OUT_DIR").unwrap()).join("necli_log_packages.rs");
    let list: Vec<_> = packages.into_iter().collect();
    fs::write(out, format!("const LOG_PACKAGES: &[&str] = &{list:#?};\nconst LOG_ROOTS: &[(&str, &str)] = &{roots:#?};\n"))
}
