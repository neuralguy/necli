from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class RiskAssessment:
    """Record a permission risk level and supporting facts"""

    level: str
    facts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PermissionRequest:
    """Describe an operation requiring a permission decision"""

    risk: RiskAssessment
    operation: str
    resources: tuple[str, ...] = ()
    parameters: dict = field(default_factory=dict)
    persistence_key: str = ""


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    """Record whether an operation is allowed"""

    allowed: bool
    reason: str = ""
