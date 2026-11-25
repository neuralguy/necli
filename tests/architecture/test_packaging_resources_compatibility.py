from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"


def test_installed_layout_resolves_state_logs_and_bundled_resource_without_creating_state(tmp_path):
    script = '''
from pathlib import Path
from necli.infrastructure.persistence import settings_store
from necli.infrastructure.configuration import logger, paths
settings_store.__file__ = str(Path.home() / "lib" / "site-packages" / "necli" / "infrastructure" / "persistence" / "settings_store.py")
logger.__file__ = str(Path.home() / "lib" / "site-packages" / "necli" / "infrastructure" / "configuration" / "logger.py")
assert settings_store.resolve_base_dir() == Path.home() / ".necli"
assert logger._resolve_log_dir() == Path.home() / ".necli" / "logs"
assert paths.resource_path("_bundle", "locales", "en.py").is_file()
assert not (Path.home() / ".necli").exists()
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={
            "PATH": str(Path(sys.executable).parent),
            "HOME": str(tmp_path),
            "PYTHONPATH": str(SRC),
            "LOGURU_AUTOINIT": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
