from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from necli.core.models.update import UpdateInfo
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.persistence.atomic import atomic_write_json


@dataclass(kw_only=True)
class RepositoryUpdateService:
    """Implement update checks against one repository and one state file."""

    repo_dir: Path
    state_file: Path
    settings: SettingsPort
    diagnostics: DiagnosticSink

    def _git(self, *args: str, timeout: int = 20) -> subprocess.CompletedProcess[str]:
        """Run Git without shell expansion in this repository."""
        return subprocess.run(
            ["git", *args],
            cwd=self.repo_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def _diagnose(self, *, event_name: str, error: Exception | None = None) -> None:
        values = {} if error is None else {"error": str(error), "error_type": type(error).__name__}
        self.diagnostics.record(
            level="warning",
            event_name=event_name,
            message="Repository update state error",
            values=values,
        )

    def _load_state(self) -> dict[str, object]:
        if not self.state_file.exists():
            return {}
        try:
            value = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            self._diagnose(event_name="repository.update.state_read_failed", error=error)
            return {}
        if not isinstance(value, dict):
            self._diagnose(event_name="repository.update.state_invalid")
            return {}
        return value

    def _save_state(self, state: dict[str, object]) -> None:
        try:
            atomic_write_json(path=self.state_file, data=state)
        except OSError as error:
            self._diagnose(event_name="repository.update.state_write_failed", error=error)

    def _record_check(self, state: dict[str, object]) -> None:
        state["last_check"] = time.time()
        self._save_state(state)

    def _remote_branch(self) -> str:
        result = self._git("symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
        name = result.stdout.strip()
        if result.returncode == 0 and name.startswith("origin/"):
            return name.removeprefix("origin/")
        return "main"

    def check(self) -> UpdateInfo:
        """Check if an upstream revision can be pulled as a fast-forward."""
        info = UpdateInfo()
        if not bool(self.settings.get(key="update_check_enabled", default=True)):
            return info

        state = self._load_state()
        last_check = state.get("last_check", 0)
        if not isinstance(last_check, (int, float)):
            last_check = 0
        if time.time() - last_check < 6 * 3600:
            return info

        probe = self._git("rev-parse", "--is-inside-work-tree")
        if probe.returncode != 0 or probe.stdout.strip() != "true":
            self._record_check(state)
            return info

        info.branch = self._remote_branch()
        fetch = self._git("fetch", "origin", info.branch)
        if fetch.returncode != 0:
            self._record_check(state)
            return info

        head_result = self._git("rev-parse", "HEAD")
        remote_ref = f"origin/{info.branch}"
        remote_result = self._git("rev-parse", "--verify", f"{remote_ref}^{{commit}}")
        if head_result.returncode != 0 or remote_result.returncode != 0:
            self._record_check(state)
            return info

        head = head_result.stdout.strip()
        info.remote_sha = remote_result.stdout.strip()
        self._record_check(state)
        if not head or not info.remote_sha or head == info.remote_sha:
            return info

        ancestor = self._git("merge-base", "--is-ancestor", "HEAD", remote_ref)
        if ancestor.returncode != 0:
            return info

        info.available = True
        log = self._git("log", "--oneline", "-n", "5", f"HEAD..{remote_ref}")
        if log.returncode == 0:
            info.commits = [line for line in log.stdout.splitlines() if line.strip()]
        return info

    def should_prompt(self, *, info: UpdateInfo) -> bool:
        """Suppress revisiting the revision that the user deferred."""
        if not info.available:
            return False
        return self._load_state().get("offered_sha", "") != info.remote_sha

    def mark_skipped_until_next(self, *, remote_sha: str) -> None:
        """Persist the revision the user chose not to install."""
        state = self._load_state()
        state["offered_sha"] = remote_sha
        self._save_state(state)

    def apply_update(self, *, branch: str) -> tuple[bool, str]:
        """Fast-forward a clean working tree and synchronize dependencies."""
        status = self._git("status", "--porcelain")
        if status.returncode != 0:
            lines = status.stderr.strip().splitlines()
            return (False, lines[-1] if lines else "Could not inspect the working tree")
        if status.stdout.strip():
            return False, "dirty"

        pull = self._git("pull", "--ff-only", "origin", branch, timeout=120)
        if pull.returncode != 0:
            lines = pull.stderr.strip().splitlines() or pull.stdout.strip().splitlines()
            return False, lines[-1] if lines else "Repository update failed"

        try:
            sync = subprocess.run(
                ["uv", "sync", "--quiet"],
                cwd=self.repo_dir,
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            self._diagnose(event_name="repository.update.dependency_sync_failed", error=error)
            return True, "sync_failed"
        if sync.returncode != 0:
            return True, "sync_failed"
        return True, ""
