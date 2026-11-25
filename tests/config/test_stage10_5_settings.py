import json
import socket
from pathlib import Path
from unittest.mock import Mock

import pytest

from necli.infrastructure.configuration.settings import SettingsAdapter
from necli.infrastructure.persistence import settings_store as settings


def test_settings_adapter_forwards_reads_and_writes(monkeypatch) -> None:
    """Check calls resolve the existing module functions with unchanged arguments"""
    adapter = SettingsAdapter()
    default = object()
    value = object()
    read = Mock(return_value=value)
    write = Mock()
    monkeypatch.setattr(target=settings, name="get", value=read)
    monkeypatch.setattr(target=settings, name="set_value", value=write)
    assert adapter.get(key="custom", default=default) is value
    read.assert_called_once_with(key="custom", default=default)
    read.reset_mock()
    assert adapter.get(key="custom") is value
    read.assert_called_once_with(key="custom", default=None)
    assert adapter.set_value(key="custom", value=value) is None
    write.assert_called_once_with(key="custom", value=value)


def test_settings_adapter_construction_is_inert(monkeypatch) -> None:
    """Check construction neither reads configuration nor touches filesystem or network"""
    blocked = Mock(side_effect=AssertionError("Construction must not perform I/O"))
    monkeypatch.setattr(target=settings, name="get", value=blocked)
    monkeypatch.setattr(target=settings, name="set_value", value=blocked)
    monkeypatch.setattr(target=Path, name="exists", value=blocked)
    monkeypatch.setattr(target=Path, name="open", value=blocked)
    monkeypatch.setattr(target=Path, name="mkdir", value=blocked)
    monkeypatch.setattr(target=socket, name="socket", value=blocked)
    SettingsAdapter()
    blocked.assert_not_called()


def test_settings_adapter_persists_values_without_mutable_aliases(isolated_necli_home, monkeypatch) -> None:
    """Check real configuration persistence stays isolated in the existing test sandbox"""
    config_file = isolated_necli_home / "config.json"
    monkeypatch.setattr(target=settings, name="CONFIG_FILE", value=config_file)
    monkeypatch.setattr(target=settings, name="_config_cache", value=None)
    monkeypatch.setattr(target=settings, name="_config_load_failed", value=False)
    adapter = SettingsAdapter()
    assert adapter.get(key="missing", default="fallback") == "fallback"
    assert not config_file.exists()
    original = {"items": ["saved"]}
    adapter.set_value(key="custom", value=original)
    original["items"].append("outside")
    assert json.loads(s=config_file.read_text(encoding="utf-8"))["custom"] == {"items": ["saved"]}
    monkeypatch.setattr(target=settings, name="_config_cache", value=None)
    restored = adapter.get(key="custom")
    assert restored == {"items": ["saved"]}
    restored["items"].append("outside")
    assert SettingsAdapter().get(key="custom") == {"items": ["saved"]}
    assert adapter.get(key="custom", default="fallback") == "fallback"


def test_settings_adapter_propagates_write_failure(monkeypatch) -> None:
    """Check the adapter does not suppress configuration storage failures"""
    error = OSError("Storage unavailable")
    monkeypatch.setattr(target=settings, name="set_value", value=Mock(side_effect=error))

    with pytest.raises(expected_exception=OSError) as caught:
        SettingsAdapter().set_value(key="custom", value="value")

    assert caught.value is error
