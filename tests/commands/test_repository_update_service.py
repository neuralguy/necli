import asyncio
import json
import subprocess
from types import SimpleNamespace

from necli.core.models.update import UpdateInfo
from necli.infrastructure.update import RepositoryUpdateService


class Diagnostics:
    def __init__(self):
        self.events = []

    def record(self, **kwargs):
        self.events.append(kwargs)


class Settings:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.reads = []

    def get(self, *, key, default=None):
        self.reads.append(key)
        return self.enabled if key == "update_check_enabled" else default


def service(tmp_path, *, name, enabled=True):
    root = tmp_path / name
    root.mkdir()
    diagnostics = Diagnostics()
    settings = Settings(enabled=enabled)
    repo = RepositoryUpdateService(
        repo_dir=root,
        state_file=root / "state.json",
        settings=settings,
        diagnostics=diagnostics,
    )
    return repo, settings, diagnostics


def result(output="", *, code=0, stderr=""):
    return SimpleNamespace(returncode=code, stdout=output, stderr=stderr)


def test_disabled_check_does_not_read_disk_or_touch_git(tmp_path, monkeypatch):
    repo, settings, _ = service(tmp_path, name="disabled", enabled=False)
    monkeypatch.setattr(repo, "_git", lambda *a, **k: 1 / 0)
    assert repo.check() == UpdateInfo()
    assert settings.reads == ["update_check_enabled"]
    assert not repo.state_file.exists()


def test_interval_limit_is_local_to_each_state_file(tmp_path, monkeypatch):
    one, _, _ = service(tmp_path, name="one")
    two, _, _ = service(tmp_path, name="two")
    one.state_file.write_text('{"last_check": 9999999999999}')
    calls = []
    monkeypatch.setattr(one, "_git", lambda *a, **k: calls.append("one") or result())
    monkeypatch.setattr(two, "_git", lambda *a, **k: calls.append("two") or result())
    assert one.check() == UpdateInfo()
    assert two.check() == UpdateInfo()
    assert calls == ["two"]
    assert "last_check" in json.loads(two.state_file.read_text())
    assert json.loads(one.state_file.read_text())["last_check"] == 9999999999999


def test_offer_suppression_persists_only_for_target_revision(tmp_path):
    one, _, _ = service(tmp_path, name="one")
    two, _, _ = service(tmp_path, name="two")
    info = UpdateInfo(available=True, remote_sha="a")
    assert one.should_prompt(info=info)
    one.mark_skipped_until_next(remote_sha="a")
    assert not one.should_prompt(info=info)
    assert one.should_prompt(info=UpdateInfo(available=True, remote_sha="b"))
    assert two.should_prompt(info=info)
    assert not one.should_prompt(info=UpdateInfo(available=False, remote_sha="c"))
    assert json.loads(one.state_file.read_text()) == {"offered_sha": "a"}


def test_bad_update_state_reports_to_own_diagnostics(tmp_path, monkeypatch):
    one, _, first_diag = service(tmp_path, name="one")
    two, _, second_diag = service(tmp_path, name="two")
    one.state_file.write_text("[1, 2]")
    two.state_file.write_text("{")
    assert one.should_prompt(info=UpdateInfo(available=True, remote_sha="x"))
    assert two.should_prompt(info=UpdateInfo(available=True, remote_sha="x"))
    assert [x["event_name"] for x in first_diag.events] == ["repository.update.state_invalid"]
    assert [x["event_name"] for x in second_diag.events] == ["repository.update.state_read_failed"]
    monkeypatch.setattr(
        "necli.infrastructure.update.atomic_write_json",
        lambda **k: (_ for _ in ()).throw(PermissionError("denied")),
    )
    one.mark_skipped_until_next(remote_sha="x")
    assert first_diag.events[-1]["event_name"] == "repository.update.state_write_failed"
    assert len(second_diag.events) == 1


def test_check_computes_fast_forward_and_commit_messages(tmp_path, monkeypatch):
    repo, _, _ = service(tmp_path, name="git")
    seen = []
    fake = {
        ("rev-parse", "--is-inside-work-tree"): result("true\n"),
        ("symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"): result("origin/feature\n"),
        ("fetch", "origin", "feature"): result(),
        ("rev-parse", "HEAD"): result("head\n"),
        ("rev-parse", "--verify", "origin/feature^{commit}"): result("new\n"),
        ("merge-base", "--is-ancestor", "HEAD", "origin/feature"): result(),
        ("log", "--oneline", "-n", "5", "HEAD..origin/feature"): result("new Fix 1\nother Fix 2\n"),
    }

    def git(*args, **kwargs):
        seen.append(args)
        return fake[args]

    monkeypatch.setattr(repo, "_git", git)
    assert repo.check() == UpdateInfo(
        available=True, branch="feature", remote_sha="new", commits=["new Fix 1", "other Fix 2"]
    )
    assert ("fetch", "origin", "feature") in seen
    assert ("merge-base", "--is-ancestor", "HEAD", "origin/feature") in seen
    assert "last_check" in json.loads(repo.state_file.read_text())


def test_check_rejects_diverged_head(tmp_path, monkeypatch):
    repo, _, _ = service(tmp_path, name="diverged")

    def git(*args, **kwargs):
        if args == ("rev-parse", "--is-inside-work-tree"):
            return result("true")
        if args == ("symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"):
            return result("", code=1)
        if args == ("rev-parse", "HEAD"):
            return result("head")
        if args == ("rev-parse", "--verify", "origin/main^{commit}"):
            return result("new")
        if args[0] == "merge-base":
            return result(code=1)
        return result()

    monkeypatch.setattr(repo, "_git", git)
    info = repo.check()
    assert info.available is False and info.branch == "main"


def test_apply_update_uses_fast_forward_and_never_runs_sync_on_dirty_tree(tmp_path, monkeypatch):
    repo, _, _ = service(tmp_path, name="apply")
    seen = []
    monkeypatch.setattr(repo, "_git", lambda *args, **kw: seen.append(args) or result(" M file"))
    assert repo.apply_update(branch="main") == (False, "dirty")
    assert seen == [("status", "--porcelain")]

    monkeypatch.setattr(repo, "_git", lambda *args, **kw: seen.append(args) or result())
    monkeypatch.setattr(
        "necli.infrastructure.update.subprocess.run",
        lambda *a, **k: seen.append(("uv",)) or result(),
    )
    assert repo.apply_update(branch="main") == (True, "")
    assert seen[-3:] == [
        ("status", "--porcelain"),
        ("pull", "--ff-only", "origin", "main"),
        ("uv",),
    ]


def test_concurrent_update_services_use_independent_state_files(tmp_path, monkeypatch):
    one, _, first = service(tmp_path, name="session_a")
    two, _, second = service(tmp_path, name="session_b")
    monkeypatch.setattr(one, "_git", lambda *args, **kwargs: result(code=1))
    monkeypatch.setattr(two, "_git", lambda *args, **kwargs: result(code=1))

    async def run():
        return await asyncio.gather(asyncio.to_thread(one.check), asyncio.to_thread(two.check))

    assert asyncio.run(run()) == [UpdateInfo(), UpdateInfo()]
    assert one.state_file.exists() and two.state_file.exists()
    assert one.state_file != two.state_file and first.events == second.events == []


def test_actual_git_directory_and_state_are_explicit(tmp_path):
    repo, _, _ = service(tmp_path, name="real")
    subprocess.run(["git", "init", "-q"], cwd=repo.repo_dir, check=True)
    assert repo._git("rev-parse", "--is-inside-work-tree").stdout.strip() == "true"
    # No origin configured: offline self-update probes remain safe.
    assert repo.check().available is False
    assert repo.state_file.exists()
