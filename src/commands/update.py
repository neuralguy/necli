"""Manage repository update checks and interactive update offers

Constants:
    STATE_FILE: Stores the update-check timestamp and deferred revision

Classes:
    UpdateInfo: Describes an available repository update

Functions:
    _repo_dir: Resolves the repository root from this module
    _git: Runs a repository command with captured output
    _load_state: Loads persisted update state as a JSON object
    _save_state: Persists update state atomically
    _record_check: Records when an update check completed
    _remote_branch: Resolves the default remote branch
    check: Checks whether the current revision is behind the remote branch
    should_prompt: Decides whether an available revision should be offered
    mark_skipped_until_next: Defers an offer until the remote revision changes
    apply_update: Pulls an available revision and synchronizes dependencies
    offer_update: Presents and handles the update choices
    startup_check: Waits briefly for a background check and offers its result
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from config.atomic import atomic_write_json
from config.i18n import t
from config.logger import logger
from config.paths import BASE_DIR
from config.settings import get
from ui.overlays import select_menu
from ui.shell import print_static

STATE_FILE = BASE_DIR / "update_check.json"


@dataclass
class UpdateInfo:
    """Describe an available repository update"""

    available: bool = False
    branch: str = ""
    remote_sha: str = ""
    commits: list[str] = field(default_factory=list)


def _repo_dir() -> Path:
    """Resolve the repository root from this module"""
    return Path(__file__).resolve().parent.parent.parent


def _git(*args: str, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    """Run a repository command with captured output"""
    return subprocess.run(
        ["git", *args],
        cwd=_repo_dir(),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _load_state() -> dict[str, object]:
    """Load persisted update state as a JSON object"""
    if not STATE_FILE.exists():
        return {}

    try:
        value = json.loads(s=STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.opt(exception=True).warning("Could not load update state")
        return {}

    if not isinstance(value, dict):
        logger.warning("Update state must contain a JSON object")
        return {}

    return value


def _save_state(state: dict[str, object]) -> None:
    """Persist update state atomically"""
    try:
        atomic_write_json(path=STATE_FILE, data=state)
    except OSError:
        logger.opt(exception=True).warning("Could not save update state")


def _record_check(state: dict[str, object]) -> None:
    """Record when an update check completed"""
    state["last_check"] = time.time()
    _save_state(state=state)


def _remote_branch() -> str:
    """Resolve the default remote branch"""
    result = _git("symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    name = result.stdout.strip()
    if result.returncode == 0 and name.startswith("origin/"):
        return name.removeprefix("origin/")

    return "main"


def check() -> UpdateInfo:
    """Check whether the current revision is behind the remote branch"""
    info = UpdateInfo()
    if not bool(get(key="update_check_enabled", default=True)):
        return info

    state = _load_state()
    last_check = state.get("last_check", 0)
    if not isinstance(last_check, (int, float)):
        last_check = 0

    if time.time() - last_check < 6 * 3600:
        return info

    probe = _git("rev-parse", "--is-inside-work-tree")
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        _record_check(state=state)
        return info

    info.branch = _remote_branch()
    fetch = _git("fetch", "origin", info.branch)
    if fetch.returncode != 0:
        _record_check(state=state)
        return info

    head_result = _git("rev-parse", "HEAD")
    remote_ref = f"origin/{info.branch}"
    remote_result = _git("rev-parse", "--verify", f"{remote_ref}^{{commit}}")
    if head_result.returncode != 0 or remote_result.returncode != 0:
        _record_check(state=state)
        return info

    head = head_result.stdout.strip()
    info.remote_sha = remote_result.stdout.strip()
    _record_check(state=state)
    if not head or not info.remote_sha or head == info.remote_sha:
        return info

    ancestor = _git("merge-base", "--is-ancestor", "HEAD", remote_ref)
    if ancestor.returncode != 0:
        return info

    info.available = True
    log = _git("log", "--oneline", "-n", "5", f"HEAD..{remote_ref}")
    if log.returncode == 0:
        info.commits = [line for line in log.stdout.splitlines() if line.strip()]

    return info


def should_prompt(info: UpdateInfo) -> bool:
    """Decide whether an available revision should be offered"""
    if not info.available:
        return False

    return _load_state().get("offered_sha", "") != info.remote_sha


def mark_skipped_until_next(remote_sha: str) -> None:
    """Defer an offer until the remote revision changes"""
    state = _load_state()
    state["offered_sha"] = remote_sha
    _save_state(state=state)


def apply_update(branch: str) -> tuple[bool, str]:
    """Pull an available revision and synchronize dependencies"""
    status = _git("status", "--porcelain")
    if status.returncode != 0:
        lines = status.stderr.strip().splitlines()
        if lines:
            return False, lines[-1]

        return False, "Could not inspect the working tree"

    if status.stdout.strip():
        return False, "dirty"

    pull = _git("pull", "--ff-only", "origin", branch, timeout=120)
    if pull.returncode != 0:
        lines = pull.stderr.strip().splitlines()
        if not lines:
            lines = pull.stdout.strip().splitlines()

        if lines:
            return False, lines[-1]

        return False, "Repository update failed"

    try:
        sync = subprocess.run(
            ["uv", "sync", "--quiet"],
            cwd=_repo_dir(),
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.opt(exception=True).warning("Dependency synchronization failed")
        return True, "sync_failed"

    if sync.returncode != 0:
        return True, "sync_failed"

    return True, ""


async def offer_update(info: UpdateInfo) -> None:
    """Present and handle the update choices"""
    for line in info.commits:
        print_static(renderable=f"  · {line}")

    choice = await select_menu(
        items=[
            {"label": t(key="update.apply")},
            {"label": t(key="update.skip")},
            {"label": t(key="update.skip_next")},
        ],
        title=t(key="update.available", short=info.remote_sha[:7]),
    )
    if choice is None or choice == 1:
        return

    if choice == 2:
        mark_skipped_until_next(remote_sha=info.remote_sha)
        return

    ok, detail = await asyncio.to_thread(apply_update, branch=info.branch)
    if ok and not detail:
        print_static(renderable=t(key="update.updated", short=info.remote_sha[:7]))
        return

    if ok and detail == "sync_failed":
        print_static(renderable=t(key="update.sync_failed"))
        return

    if detail == "dirty":
        print_static(renderable=t(key="update.dirty"))
        return

    print_static(renderable=t(key="update.failed", error=detail))


async def startup_check(fetch_task: asyncio.Task[UpdateInfo] | None = None) -> None:
    """Wait briefly for a background check and offer its result"""
    try:
        if fetch_task is None:
            info = await asyncio.to_thread(check)
        else:
            info = await asyncio.wait_for(
                fut=asyncio.shield(arg=fetch_task),
                timeout=5,
            )
    except TimeoutError:
        return
    except Exception:
        logger.opt(exception=True).warning("Update check failed")
        return

    if not should_prompt(info=info):
        return

    try:
        await offer_update(info=info)
    except Exception:
        logger.opt(exception=True).warning("Update offer failed")
