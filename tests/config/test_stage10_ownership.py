import importlib


def test_config_defaults_stay_headless_and_preserve_ui_settings(tmp_path, monkeypatch) -> None:
    """Check removed UI defaults remain available through caller-provided defaults"""
    monkeypatch.setenv("NECLI_HOME", str(tmp_path))
    settings = importlib.import_module("necli.infrastructure.persistence.settings_store")
    monkeypatch.setattr(settings, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(settings, "_config_cache", None)
    monkeypatch.setattr(settings, "_config_load_failed", False)
    assert settings.get(key="language", default="en") == "en"
    assert settings.get(key="display_full_blocks_full", default=["*"]) == ["*"]
    settings.set_value(key="language", value="ru")
    settings.set_value(key="display_full_blocks_full", value=["!", "*"])
    assert settings.get(key="language", default="en") == "ru"
    assert settings.get(key="display_full_blocks_full", default=["*"]) == ["!", "*"]
