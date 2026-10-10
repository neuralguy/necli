from pathlib import Path


def capture_file_states(
    working_dir: str,
    paths: set[str],
) -> dict[str, tuple[float, int] | None]:
    """Capture modification times and sizes for selected workspace files"""
    root = Path(working_dir).resolve()
    states: dict[str, tuple[float, int] | None] = {}

    for path in paths:
        file_path = Path(path)

        if not file_path.is_absolute():
            file_path = root / file_path

        try:
            normalized_path = str(file_path.resolve(strict=False).relative_to(root))
        except (OSError, RuntimeError, ValueError):
            continue

        try:
            stat_result = file_path.stat()
        except FileNotFoundError:
            states[normalized_path] = None
            continue
        except OSError:
            continue

        if file_path.is_file():
            states[normalized_path] = (stat_result.st_mtime, stat_result.st_size)

    return states


class WorkspaceFileStateReader:
    """Capture file metadata without starting a watcher"""

    def capture(self, *, working_dir: str, paths: set[str]) -> dict[str, tuple[float, int] | None]:
        """Return workspace-relative file metadata for requested paths"""
        return capture_file_states(working_dir=working_dir, paths=paths)
