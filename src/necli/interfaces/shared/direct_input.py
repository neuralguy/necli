import errno
from pathlib import Path


def direct_file(*, text: str, working_directory: Path) -> Path | None:
    """Find a regular file when the entire direct input names a path"""
    value = text.strip()

    if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
        value = value[1:-1]

    if not value or "\0" in value:
        return None

    path = working_directory / value

    try:
        if path.is_file():
            return path
    except OSError as error:
        if error.errno != errno.ENAMETOOLONG:
            raise

    return None
