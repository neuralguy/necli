"""Register Telegram observers for background jobs and subagent runs

Functions:
    setup: Registers background and subagent observers
"""

from __future__ import annotations

from telegram.background_views import register_observer as register_background_observer
from telegram.subagent_views import register_observer as register_subagent_observer


def setup() -> None:
    """Register background and subagent observers"""
    register_background_observer()
    register_subagent_observer()
