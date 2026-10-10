from necli.core.ports.workspace import WorkspaceProvisioner
from necli.infrastructure.configuration.paths import SUBAGENTS_DIR
from necli.infrastructure.workspace.git import GitWorktreeProvisioner


def create_workspace_provisioner() -> WorkspaceProvisioner:
    """Build the Git worktree workspace provisioner"""

    return GitWorktreeProvisioner(scratch_root=SUBAGENTS_DIR)
