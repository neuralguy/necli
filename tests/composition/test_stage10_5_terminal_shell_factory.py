import importlib
import sys
from types import ModuleType

def test_shell_factory_passes_required_dependencies_and_owns_localization(monkeypatch, tmp_path):
    """Construct two shells with independent settings, not a process-global UI."""
    fake_shell_module = ModuleType("necli.interfaces.cli.ui.shell")
    created = []

    class Shell:
        def __init__(self, **kwargs):
            created.append(kwargs)

    fake_shell_module.Shell = Shell
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "necli.interfaces.cli.ui.shell", fake_shell_module)
        sys.modules.pop("necli.bootstrap.terminal_shell", None)
        try:
            module = importlib.import_module("necli.bootstrap.terminal_shell")
            config_a = {"language": "en"}
            config_b = {"language": "ru"}

            class Settings:
                def __init__(self, values):
                    self.values = values

                def get(self, *, key, default=None):
                    return self.values.get(key, default)

            common = {
                "display": object(),
                "slash_commands": (("/help", "help"),),
                "history_path": tmp_path / "shell-history",
                "log_debug": lambda *a: None,
                "log_warning": lambda *a: None,
                "atomic_write": lambda **kw: None,
            }
            shell_a = module.bind_terminal_shell(settings=Settings(config_a), **common)(
                working_dir="a"
            )
            shell_b = module.bind_terminal_shell(settings=Settings(config_b), **common)(
                working_dir="b"
            )
            assert type(shell_a) is Shell and type(shell_b) is Shell
            assert len(created) == 2
            assert set(created[0]) == {
                "working_dir",
                "ui",
                "slash_commands",
                "history_path",
                "log_debug",
                "log_warning",
                "atomic_write",
            }
            assert created[0]["working_dir"] == "a"
            assert created[1]["working_dir"] == "b"
            assert created[0]["history_path"] == tmp_path / "shell-history"
            assert created[0]["ui"].display is common["display"]
            assert created[0]["ui"].localization.get_lang() == "en"
            assert created[1]["ui"].localization.get_lang() == "ru"
            config_a["language"] = "ru"
            assert created[0]["ui"].localization.get_lang() == "ru"
        finally:
            sys.modules.pop("necli.bootstrap.terminal_shell", None)


def test_collapsible_history_long_paste_uses_explicit_localizer(tmp_path):
    """Load a pasted message using the supplied localizer."""
    from necli.interfaces.cli.ui.shell import _CollapsibleFileHistory
    history_path = tmp_path / "shell-history"
    history_path.write_text("\n# 2026-10-08\n+" + "x" * 5200 + "\n")
    translations = []

    class Localization:
        def t(self, *, key, n):
            translations.append((key, n))
            return f"[{n} chars]"

    history = _CollapsibleFileHistory(
        filename=str(history_path), localization=Localization(), log_warning=lambda _: None
    )
    result = list(history.load_history_strings())
    assert len(result) == 1
    assert result[0].startswith("[5200 chars")
    assert history.resolve(string=result[0]) == "x" * 5200
    assert translations == [("prompt.pasted_chars", 5200)]
