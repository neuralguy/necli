"""Public skill facade with lazy imports."""

from __future__ import annotations

from importlib import import_module

_LAZY = {
    "activate_skill": ("skills.manager", "activate_skill"),
    "consume_pending_messages": ("skills.manager", "consume_pending_messages"),
    "create_skill": ("skills.manager", "create_skill"),
    "deactivate_skill": ("skills.manager", "deactivate_skill"),
    "discover_skills": ("skills.manager", "discover_skills"),
    "is_skill_active": ("skills.manager", "is_skill_active"),
    "is_user_skill": ("skills.manager", "is_user_skill"),
    "load_skill": ("skills.manager", "load_skill"),
    "remove_skill": ("skills.manager", "remove_skill"),
    "reset_active_skills": ("skills.manager", "reset_active_skills"),
}


def __getattr__(name: str):
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(name)
    module_name, attr = target
    value = getattr(import_module(module_name), attr)
    globals()[name] = value
    return value


__all__ = list(_LAZY)
