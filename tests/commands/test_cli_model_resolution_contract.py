import pytest


class Settings:
    def get(self, *, key, default=None):
        return default


def test_model_resolver_consumes_supplied_catalog(monkeypatch):
    from io import StringIO

    from rich.console import Console

    from necli.interfaces.cli.commands import helpers

    stream = StringIO()
    monkeypatch.setattr(helpers, "_console", Console(file=stream, force_terminal=False))
    monkeypatch.setattr(helpers, "theme_color", lambda *, role, settings: "red")
    calls = []

    def resolve_model(name):
        calls.append(name)
        return "resolved" if name == "alias" else None

    def list_models():
        return ["alpha", "beta"]

    assert (
        helpers._resolve_or_exit(
            name="alias",
            settings=Settings(),
            resolve_model=resolve_model,
            list_models=list_models,
        )
        == "resolved"
    )
    with pytest.raises(SystemExit) as exc:
        helpers._resolve_or_exit(
            name="missing",
            settings=Settings(),
            resolve_model=resolve_model,
            list_models=list_models,
        )
    assert exc.value.code == 1
    assert calls == ["alias", "missing"]
    assert "alpha" in stream.getvalue() and "beta" in stream.getvalue()
