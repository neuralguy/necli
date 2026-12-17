use chrono::Local;
use std::{
    fs, io,
    path::{Path, PathBuf},
};

/// List persisted HTML reports from newest to oldest.
pub fn list_reports(report_directory: &Path) -> io::Result<Vec<PathBuf>> {
    if !report_directory.is_dir() {
        return Ok(Vec::new());
    }
    let mut reports = Vec::new();
    for file in fs::read_dir(report_directory)? {
        let file = file?;
        let name = file.file_name();
        let name = name.to_string_lossy();
        #[cfg(windows)]
        let name = name.to_ascii_lowercase();
        if name.starts_with("report-") && name.ends_with(".html") {
            reports.push(file.path());
        }
    }
    reports.sort_by(|a, b| b.cmp(a));
    Ok(reports)
}

pub fn write_report(html_text: &str, report_directory: &Path) -> io::Result<PathBuf> {
    fs::create_dir_all(report_directory)?;
    let path = report_directory.join(format!(
        "report-{}.html",
        Local::now().format("%Y-%m-%d-%H%M%S")
    ));
    #[cfg(windows)]
    let html_text = html_text.replace('\n', "\r\n");
    fs::write(&path, html_text)?;
    Ok(path)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_sorted_reports() -> io::Result<()> {
        let d = tempfile::tempdir()?;
        let dir = d.path().join("insights");
        assert!(list_reports(&dir)?.is_empty());
        let p = write_report("Здравствуйте", &dir)?;
        assert_eq!(fs::read_to_string(&p)?, "Здравствуйте");
        fs::write(dir.join("ignore.html"), "")?;
        fs::write(dir.join("report-0.html"), "")?;
        assert_eq!(list_reports(&dir)?, vec![p, dir.join("report-0.html")]);
        Ok(())
    }
}
