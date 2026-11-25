from io import StringIO

from rich.console import Console

from necli.interfaces.cli.commands import onboarding


def test_onboarding_header_has_no_decorative_prefix(bound_ui_settings, monkeypatch):
    """Render the setup header without a decorative symbol before its tagline"""
    monkeypatch.setattr(target=onboarding, name="tr", value=lambda *, key, **kwargs: key)
    panel = onboarding._hero_panel(step=1, total=3, title_key="onboarding.title_lang")
    assert panel.renderable.renderable.plain.splitlines()[0] == "  welcome.tagline"
    output = StringIO()
    Console(file=output, width=100, color_system=None).print(panel)
    assert "welcome.tagline" in output.getvalue()
    assert "✦" not in output.getvalue()
    assert "onboarding.step: onboarding.title_lang" in output.getvalue()

