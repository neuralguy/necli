import os

from necli.core.ports.settings import SettingsPort


def default_model(*, settings: SettingsPort) -> str:
    """Return the environment-selected model or configured fallback"""
    model = os.getenv(key="NECLI_MODEL")

    if model is not None:
        return model

    return str(settings.get(key="model", default="Claude Opus 5"))
