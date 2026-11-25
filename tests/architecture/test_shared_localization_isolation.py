from __future__ import annotations

from necli.interfaces.shared.localization import Localization, t


class _Settings:
    def __init__(self, language: str) -> None:
        self.values = {"language": language}

    def get(self, *, key: str, default: object = None) -> object:
        return self.values.get(key, default)

    def set_value(self, *, key: str, value: object) -> None:
        self.values[key] = value


def test_localization_settings_are_isolated_between_frontends() -> None:
    """Changing one frontend's language must not mutate another's settings."""
    russian_settings, english_settings = _Settings("ru"), _Settings("en")
    russian = Localization(settings=russian_settings)
    english = Localization(settings=english_settings)

    russian_translation = t(key="common.cancel", language="ru")
    english_translation = t(key="common.cancel", language="en")
    assert russian_translation != english_translation
    assert russian.t(key="common.cancel") == russian_translation
    assert english.t(key="common.cancel") == english_translation

    russian.set_lang(lang="en")
    assert russian_settings.get(key="language") == "en"
    assert english_settings.get(key="language") == "en"
    assert russian.t(key="common.cancel") == english_translation
    assert english.t(key="common.cancel") == english_translation

    english.set_lang(lang="ru")
    assert russian_settings.get(key="language") == "en"
    assert english_settings.get(key="language") == "ru"
    assert russian.t(key="common.cancel") == english_translation
    assert english.t(key="common.cancel") == russian_translation
