from necli.core.models.filesystem import IGNORE_DIRS



def is_ignored_dir(name: str) -> bool:
    """Report whether a directory name is explicitly ignored or ends in egg-info"""
    if name in IGNORE_DIRS:
        return True

    return name.endswith(".egg-info")
