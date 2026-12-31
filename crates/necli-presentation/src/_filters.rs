use crate::core::models::filesystem::IGNORE_DIRS;

const IGNORED_SUFFIXES: &[&str] = &[
    ".pyc", ".pyo", ".so", ".dylib", ".dll", ".exe", ".o", ".obj", ".class", ".jar", ".png",
    ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".zip", ".tar", ".gz", ".bz2", ".7z", ".rar",
    ".woff", ".woff2", ".ttf", ".eot", ".pdf", ".doc", ".docx", ".pptx", ".ppt", ".xls", ".xlsx",
];

pub fn should_ignore(name: &str, is_dir: bool) -> bool {
    name.starts_with('.')
        || (is_dir && IGNORE_DIRS.contains(&name))
        || (!is_dir && IGNORED_SUFFIXES.iter().any(|suffix| name.ends_with(suffix)))
}
