import os

from necli.application.workspace_context import get_working_dir, resolve_path
from necli.core.models.permission import RiskAssessment


def assess_write_paths(*, paths: tuple[str, ...], facts: tuple[str, ...]) -> RiskAssessment:
    """Assess actual target paths without depending on a tool name or frontend"""
    working_directory = os.path.realpath(filename=get_working_dir())

    for path in paths:
        try:
            resolved = os.path.realpath(filename=str(resolve_path(path=path)))
        except (OSError, ValueError):
            return RiskAssessment(level="destructive", facts=facts)

        if any(
            resolved == directory or resolved.startswith(f"{directory}{os.sep}")
            for directory in (
                "/etc",
                "/usr",
                "/bin",
                "/sbin",
                "/boot",
                "/lib",
                "/var/lib",
                "/System",
                "/Library",
                "/Windows",
            )
        ):
            return RiskAssessment(level="destructive", facts=facts)

        if resolved != working_directory and not resolved.startswith(
            f"{working_directory}{os.sep}"
        ):
            return RiskAssessment(level="destructive", facts=facts)

        if f"{os.sep}.ssh{os.sep}" in resolved or resolved.endswith("/.env"):
            return RiskAssessment(level="destructive", facts=facts)

    return RiskAssessment(level="tool", facts=facts)
