"""Define immutable values shared across application packages

Constants:
    DEFAULT_CONTEXT_LIMIT: Supplies the context fallback for models without metadata
    RESET: Resets ANSI terminal styling
    DIM: Enables dim ANSI terminal styling
    BOLD: Enables bold ANSI terminal styling
    BAR_FILLED_START: Marks the start of the filled status-bar segment
    BAR_FILLED_END: Marks the end of the filled status-bar segment
    BAR_EMPTY_START: Marks the start of the empty status-bar segment
    BAR_EMPTY_END: Marks the end of the empty status-bar segment
    TARGET_MODEL: Selects the environment or configuration model fallback
    IGNORE_DIRS: Lists directory names excluded from project traversal
    READ_ONLY_TOOLS: Lists tools allowed by read-only execution policies

Functions:
    is_ignored_dir: Reports whether a directory name is excluded from traversal
"""

from __future__ import annotations

import os

from config.settings import get

DEFAULT_CONTEXT_LIMIT = 1_000_000

RESET = "\x1b[0m"
DIM = "\x1b[2m"
BOLD = "\x1b[1m"

BAR_FILLED_START = "\x00BF\x00"
BAR_FILLED_END = "\x00BE\x00"
BAR_EMPTY_START = "\x00ES\x00"
BAR_EMPTY_END = "\x00EE\x00"

TARGET_MODEL: str = os.getenv(
    key="NECLI_MODEL",
    default=get(key="model", default="Claude Opus 5"),
)


# Directory names excluded by file traversal, grep, snapshots, and project statistics
IGNORE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        "node_modules",
        "bower_components",
        "vendor",
        ".venv",
        "venv",
        "env",
        ".env",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        ".next",
        ".nuxt",
        ".tox",
        ".nox",
        ".cache",
        ".idea",
        ".vscode",
        ".eggs",
        ".data",
        "logs",
    }
)


def is_ignored_dir(name: str) -> bool:
    """Report whether a directory name is explicitly ignored or ends in egg-info"""
    if name in IGNORE_DIRS:
        return True
    return bool(name.endswith(".egg-info"))


# Tools whose execution contract cannot modify project or external state
READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "read",
        "grep",
        "lsp_references",
        "memory",
    }
)
