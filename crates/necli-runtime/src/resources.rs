use necli_infra::{
    configuration::paths::set_bundle_root, persistence::settings_store::developer_checkout_dir,
};
use necli_resources::{BUNDLE_DIR, PACKAGED_RESOURCES};
use std::{fs, io, path::Path};
use tempfile::TempDir;

pub fn prepare_bundle() -> io::Result<Option<TempDir>> {
    let source = Path::new(BUNDLE_DIR);
    if developer_checkout_dir().is_some() && source.is_dir() {
        set_bundle_root(source.to_owned())?;
        return Ok(None);
    }

    let directory = tempfile::Builder::new().prefix("necli-assets-").tempdir()?;
    let root = directory.path().join("src");
    for &(name, data) in PACKAGED_RESOURCES {
        let destination = root.join(name);
        if let Some(parent) = destination.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::write(destination, data)?;
    }
    set_bundle_root(root.join("necli/resources/bundle"))?;
    Ok(Some(directory))
}
