from necli.core.models.git import GitFile, GitSnapshot, LineStats


def test_git_snapshot_aggregates_file_stats() -> None:
    snapshot = GitSnapshot(root="/work", branch="main", files=[GitFile(path="a", stats=LineStats(added=2)), GitFile(path="b", stats=LineStats(deleted=3))])
    assert snapshot.total == LineStats(added=2, deleted=3)
