"""Tracks files used and changed by tools during an agent session

Classes:
    StepTracker - Stores workspace paths, metadata baselines, and current-step agent writes
        record - Records successful file access and its resulting metadata state
        reset - Clears paths changed before the next agent step
"""

from dataclasses import dataclass, field

from agent.fs_watcher import capture_file_states
from tools.runtime.models import ToolCall, ToolResult


@dataclass
class StepTracker:
    """Store workspace paths known to the model and changed in the current step"""

    files_changed: set[str] = field(default_factory=set)
    files_used: set[str] = field(default_factory=set)
    file_states: dict[str, tuple[float, int] | None] = field(default_factory=dict)

    def record(self, call: ToolCall, result: ToolResult, working_dir: str) -> None:
        """Record successful file access and its resulting metadata state"""
        if result.status != "ok":
            return

        tracked_paths: set[str] = set()

        if call.tool_name == "read":
            tracked_paths.add(call.args["path"])

        if call.tool_name == "create_file":
            tracked_paths.add(call.args["path"])
            self.files_changed.add(call.args["path"])

        if call.tool_name == "patch_file" and " updated (" in result.output:
            tracked_paths.add(call.args["path"])
            self.files_changed.add(call.args["path"])

        if call.tool_name == "docx":
            if call.args["action"] in {"create", "edit", "inspect"}:
                tracked_paths.add(call.args["path"])

            if call.args["action"] in {"create", "edit"}:
                self.files_changed.add(call.args["path"])

        if call.tool_name == "pptx":
            if call.args["action"] in {"create", "edit", "inspect", "validate", "render"}:
                tracked_paths.add(call.args["path"])

            if call.args["action"] in {"create", "edit"}:
                output_path = call.args["path"]

                if call.args["action"] == "edit" and call.args.get("out"):
                    output_path = call.args["out"]

                tracked_paths.add(output_path)
                self.files_changed.add(output_path)

            if call.args["action"] == "render" and call.args.get("out"):
                tracked_paths.add(call.args["out"])
                self.files_changed.add(call.args["out"])

        if not tracked_paths:
            return

        states = capture_file_states(working_dir=working_dir, paths=tracked_paths)
        self.files_used.update(states)
        self.file_states.update(states)

    def reset(self) -> None:
        """Clear paths changed before the next agent step"""
        self.files_changed.clear()
