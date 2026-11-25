from necli.infrastructure.filesystem.policy import is_ignored_dir
from necli.interfaces.cli.ui._filters import should_ignore


def test_file_filter_applies_directory_policy_and_file_extensions():
    for name in ("node_modules", "__pycache__", "build", ".data"):
        assert should_ignore(name, is_dir=True)
        assert is_ignored_dir(name)
    assert is_ignored_dir("wheel.egg-info")
    assert should_ignore("worker.py", is_dir=False) is False
    assert should_ignore("photo.png", is_dir=False) is True
    assert should_ignore("project.py", is_dir=True) is False

