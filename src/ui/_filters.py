"""Filter filesystem entries shared by completion and file-context expansion

Functions:
    should_ignore - Reports whether a filesystem entry should be excluded
"""

import config


def should_ignore(name: str, is_dir: bool) -> bool:
    """Report whether a filesystem entry should be excluded"""

    if name.startswith("."):
        return True

    if is_dir and name in config.IGNORE_DIRS:
        return True

    if not is_dir:
        # These suffixes identify binary or generated files excluded from UI discovery
        for suffix in (
            ".pyc",
            ".pyo",
            ".so",
            ".dylib",
            ".dll",
            ".exe",
            ".o",
            ".obj",
            ".class",
            ".jar",
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
            ".ico",
            ".webp",
            ".zip",
            ".tar",
            ".gz",
            ".bz2",
            ".7z",
            ".rar",
            ".woff",
            ".woff2",
            ".ttf",
            ".eot",
            ".pdf",
            ".doc",
            ".docx",
            ".ppt",
            ".pptx",
            ".xls",
            ".xlsx",
        ):
            if name.endswith(suffix):
                return True

    return False
