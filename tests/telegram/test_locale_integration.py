from __future__ import annotations

import ast
from pathlib import Path
from string import Formatter
from unittest.mock import Mock

import pytest

from necli.interfaces.shared.localization import Localization
from necli.resources.bundle.locales.en import EN
from necli.resources.bundle.locales.ru import RU


@pytest.mark.parametrize("language,table", [("en", EN), ("ru", RU)])
def test_telegram_locale_keys_resolve_without_duplicates(language, table):
    """Resolve each new Telegram string directly in both locale tables"""
    keys = {
        "tgm.stale_menu", "tgm.confirm_removal", "tgm.confirm_btn", "tgm.cancel_btn",
        "tgm.provider_type", "tgm.provider_models", "tgm.unknown_effort",
        "tgm.attachment_unsupported", "tgm.photo_download_failed", "tgm.cmd_start", "tgm.cmd_plan",
    }
    settings = Mock()
    settings.get.return_value = language
    localization = Localization(settings=settings)
    path = Path(__file__).resolve().parents[2] / "src/necli/resources/bundle/locales" / f"{language}.py"
    tree = ast.parse(source=path.read_text(encoding="utf-8"))
    dictionary = next(node.value for node in tree.body if isinstance(node, ast.AnnAssign))
    literals = [node.value for node in dictionary.keys if isinstance(node, ast.Constant)]

    for key in keys:
        assert literals.count(key) == 1
        assert key in table
        assert localization.t(key=key) == table[key] != key
        assert {field for _, field, _, _ in Formatter().parse(table[key]) if field is not None} == set()


def test_english_telegram_help_mentions_remote_input_and_commands():
    """Keep the terminal help guide aligned with the remote input surface"""
    guide = EN["help.guide.tg"]
    assert all(term in guide for term in ("/start", "/plan", "Photos", "attachments"))
