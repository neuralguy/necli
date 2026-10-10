from dataclasses import dataclass, field


@dataclass
class UpdateInfo:
    """Describe an available remote revision without infrastructure dependencies."""

    available: bool = False
    branch: str = ""
    remote_sha: str = ""
    commits: list[str] = field(default_factory=list)
