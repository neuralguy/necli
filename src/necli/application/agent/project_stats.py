from dataclasses import dataclass, field

from necli.core.ports.workspace import FileStateReader
from necli.core.models.tools import ToolResult


@dataclass
class StepTracker:
    """Store workspace paths known to the model and changed in the current step"""

    files_changed: set[str] = field(default_factory=set)
    files_used: set[str] = field(default_factory=set)
    file_states: dict[str, tuple[float, int] | None] = field(default_factory=dict)

    def record(self, result: ToolResult, working_dir: str, *, file_state: FileStateReader) -> None:
        """Record filesystem resources affected by tool execution"""
        filesystem_effects = [
            effect
            for effect in result.effects
            if effect.metadata.get("resource_type") == "filesystem"
        ]

        for effect in filesystem_effects:
            if effect.kind in {"create", "modify", "delete"}:
                self.files_changed.add(effect.resource)

        tracked_paths = {
            effect.resource
            for effect in filesystem_effects
            if effect.kind in {"read", "create", "modify", "delete"}
        }

        if not tracked_paths:
            return

        states = file_state.capture(working_dir=working_dir, paths=tracked_paths)
        self.files_used.update(states)
        self.file_states.update(states)

    def reset(self) -> None:
        """Clear paths changed before the next agent step"""
        self.files_changed.clear()

    def clear(self) -> None:
        """Forget every path and baseline recorded by the replaced session"""
        self.files_changed.clear()
        self.files_used.clear()
        self.file_states.clear()
