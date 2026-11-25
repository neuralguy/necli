import pytest

import necli.interfaces.shared.time as session_time
from necli.interfaces.shared.localization import Localization, format_duration, plural, t
from necli.interfaces.shared.time import format_relative
from necli.resources.bundle.locales import EN, RU


class MemorySettings:
    """Store language values through the settings port contract"""

    def __init__(self) -> None:
        """Initialize isolated settings state"""
        self.values: dict[str, object] = {}

    def get(self, *, key: str, default: object = None) -> object:
        """Return a stored setting or the supplied default"""
        return self.values.get(key, default)

    def set_value(self, *, key: str, value: object) -> None:
        """Persist a setting in isolated state"""
        self.values[key] = value


def test_translation_and_plural_templates() -> None:
    """Check locale text and template interpolation"""
    assert t(key="common.cancel") == "Cancel"
    assert t(key="common.cancel", language="ru") == "Отмена"
    assert t(key="welcome.lsp_ready", n=2) == "2 servers ready"
    assert t(key="welcome.lsp_ready", language="ru", n=2) == "2 сервера готовы"
    assert t(key="welcome.lsp_ready", language="ru", n="21 total") == "21 сервер готов"
    assert t(key="welcome.lsp_ready", n=True) == "1 server ready"
    assert t(key="welcome.lsp_ready", n="none") == "0 servers ready"
    assert t(key="welcome.lsp_ready") == EN["welcome.lsp_ready"]


def test_translation_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check missing locale keys and unknown languages"""
    assert "test.english_only" not in RU

    with monkeypatch.context() as scoped:
        scoped.setitem(dic=EN, name="test.english_only", value="English fallback")
        assert t(key="test.english_only", language="ru") == "English fallback"

    assert t(key="missing.key", language="ru") == "missing.key"
    assert t(key="common.cancel", language="unsupported") == "Cancel"


@pytest.mark.parametrize(
    "n,expected",
    [
        (0, "many"),
        (1, "one"),
        (2, "few"),
        (4, "few"),
        (5, "many"),
        (11, "many"),
        (12, "many"),
        (14, "many"),
        (21, "one"),
        (22, "few"),
        (-1, "one"),
    ],
)
def test_plural_rules(n: int, expected: str) -> None:
    """Check English and Russian plural selection"""
    assert plural(n, "one", "few", "many", language="ru") == expected
    assert plural(n, "only", language="ru") == "only"

    if abs(n) == 1:
        assert plural(n, "one", "many") == "one"
    else:
        assert plural(n, "one", "many") == "many"


def test_plural_requires_forms() -> None:
    """Check the existing empty-form error"""

    with pytest.raises(expected_exception=ValueError, match="at least one word form"):
        plural(n=1)


@pytest.mark.parametrize(
    "seconds,options,en,ru",
    [
        (0, {}, "0s", "0с"),
        (3661, {}, "1h 1m 1s", "1ч 1м 1с"),
        (59.96, {"decimal_seconds": True}, "1m", "1м"),
        (0.04, {"decimal_seconds": True}, "0s", "0с"),
        (1.25, {"decimal_seconds": True}, "1.2s", "1.2с"),
        (0.125, {"decimal_seconds": True, "milliseconds": True}, "125ms", "125мс"),
        (1, {"milliseconds": True}, "1s", "1с"),
    ],
)
def test_duration_units(seconds: float, options: dict[str, bool], en: str, ru: str) -> None:
    """Check localized duration and precision boundaries"""
    assert format_duration(seconds=seconds, **options) == en
    assert format_duration(seconds=seconds, language="ru", **options) == ru


@pytest.mark.parametrize("seconds", [-1, float("nan"), float("inf"), "invalid", None])
def test_invalid_duration(seconds: object) -> None:
    """Check invalid duration normalization"""
    assert format_duration(seconds=seconds) == "0s"


def test_configured_localization_reads_live_settings() -> None:
    """Check dynamic language without global state"""
    settings = MemorySettings()
    localization = Localization(settings=settings)
    independent = Localization(settings=MemorySettings())
    assert localization.get_lang() == "en"
    localization.set_lang(lang="ru")
    assert settings.get(key="language") == "ru"
    assert localization.t(key="common.cancel") == "Отмена"
    assert localization.plural(2, "one", "few", "many") == "few"
    assert localization.format_duration(seconds=0.5, milliseconds=True) == "500мс"
    assert independent.t(key="common.cancel") == "Cancel"
    assert t(key="common.cancel") == "Cancel"
    settings.set_value(key="language", value="en")
    assert localization.t(key="common.cancel") == "Cancel"
    settings.set_value(key="language", value="unsupported")
    assert localization.get_lang() == "en"
    localization.set_lang(lang="unsupported")
    assert settings.get(key="language") == "en"


def test_session_time_has_explicit_language(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check the session seam without a UI dependency"""
    monkeypatch.setattr(target=session_time.time, name="time", value=lambda: 120.0)
    assert format_relative(ts=0.0) == "2 minutes ago"
    assert format_relative(ts=0.0, language="ru") == "2 minutes ago"

