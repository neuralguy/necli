use std::{
    fs,
    process::{Command, Stdio},
    time::Duration,
};
use wait_timeout::ChildExt;
/// Like the source, conversion requires an existing LibreOffice installation.
/// A fresh profile per operation isolates simultaneous conversions.
pub fn export_pdf(data: &[u8]) -> Result<Vec<u8>, String> {
    let paths = std::env::var_os("PATH").unwrap_or_default();
    let executable = ["libreoffice", "soffice"]
        .into_iter()
        .find_map(|name| {
            std::env::split_paths(&paths)
                .map(|dir| dir.join(format!("{name}{}", std::env::consts::EXE_SUFFIX)))
                .find(|p| p.is_file())
                .and_then(|p| p.canonicalize().ok())
        })
        .ok_or("PDF export requires LibreOffice (libreoffice or soffice on PATH)")?;
    let dir = tempfile::tempdir().map_err(|e| e.to_string())?;
    let workdir = dir.path();
    let source = workdir.join("presentation.pptx");
    fs::write(&source, data).map_err(|e| e.to_string())?;
    let profile = url::Url::from_file_path(workdir.join("profile"))
        .map_err(|_| "invalid LibreOffice profile path")?;
    let stdout = workdir.join("stdout");
    let stderr = workdir.join("stderr");
    let mut process = Command::new(executable)
        .arg(format!("-env:UserInstallation={profile}"))
        .args([
            "--headless",
            "--convert-to",
            "pdf:impress_pdf_Export",
            "--outdir",
        ])
        .arg(workdir)
        .arg(&source)
        .current_dir(workdir)
        .stdin(Stdio::null())
        .stdout(fs::File::create(&stdout).map_err(|e| e.to_string())?)
        .stderr(fs::File::create(&stderr).map_err(|e| e.to_string())?)
        .spawn()
        .map_err(|e| e.to_string())?;
    let Some(status) = process
        .wait_timeout(Duration::from_secs(60))
        .map_err(|e| e.to_string())?
    else {
        let _ = process.kill();
        let _ = process.wait();
        return Err("LibreOffice PDF export timed out".into());
    };
    let output = source.with_extension("pdf");
    if !status.success() || !output.is_file() {
        let mut bytes = fs::read(stderr).unwrap_or_default();
        if bytes.is_empty() {
            bytes = fs::read(stdout).unwrap_or_default()
        }
        return Err(format!(
            "LibreOffice did not produce a PDF (exit {}): {}",
            status.code().unwrap_or(-1),
            String::from_utf8_lossy(&bytes).trim()
        ));
    }
    fs::read(output).map_err(|e| e.to_string())
}
