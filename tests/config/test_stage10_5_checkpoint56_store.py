from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from necli.infrastructure import configuration as config
from necli.infrastructure.persistence import settings_store as settings
from necli.infrastructure.persistence import settings_store as settings_storage


def _isolated_settings(monkeypatch, tmp_path: Path) -> Path:
    target = tmp_path / "settings.json"
    monkeypatch.setattr(settings_storage, "CONFIG_FILE", target)
    monkeypatch.setattr(settings_storage, "_config_cache", None)
    monkeypatch.setattr(settings_storage, "_config_load_failed", False)
    return target


def test_root_facade_and_settings_module_share_one_snapshot(monkeypatch, tmp_path):
    config_file = _isolated_settings(monkeypatch, tmp_path)
    config.set_value(key="active_api", value="first")
    assert settings.get(key="active_api") == "first"
    settings.set_value(key="active_api_model", value="model-v2")
    assert config.get_active_api() == "first"
    assert config.get_active_api_model() == "model-v2"
    assert json.loads(config_file.read_text(encoding="utf-8"))["active_api_model"] == "model-v2"


def test_concurrent_public_writers_share_lock_and_preserve_all_updates(monkeypatch, tmp_path):
    config_file = _isolated_settings(monkeypatch, tmp_path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda n: (
                    config.set_value(key=f"parallel_{n}", value=n)
                    if n % 2
                    else settings.set_value(key=f"parallel_{n}", value=n)
                ),
                range(32),
            )
        )
    assert results == [None] * 32
    disk = json.loads(config_file.read_text(encoding="utf-8"))
    assert all(disk[f"parallel_{n}"] == n for n in range(32))


def test_unreadable_config_is_not_overwritten_via_root_facade(monkeypatch, tmp_path):
    config_file = _isolated_settings(monkeypatch, tmp_path)
    config_file.write_text('{"broken":', encoding="utf-8")
    assert config.get(key="active_api", default="fallback") == ""
    config.set_value(key="active_api", value="new")
    assert config_file.read_text(encoding="utf-8") == '{"broken":'


