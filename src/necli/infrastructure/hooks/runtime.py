from collections.abc import Mapping
from pathlib import Path

from necli.core.models.primitives import JsonValue
from necli.infrastructure.hooks.runner import run_hooks


class RuntimeHooks:
    """Execute configured hooks and return neutral outcome mappings"""

    def run(
        self, *, event: str, payload: Mapping[str, JsonValue], working_directory: Path
    ) -> Mapping[str, JsonValue]:
        """Map the concrete hook outcome to JSON-compatible fields"""
        outcome = run_hooks(event=event, payload=dict(payload), working_dir=str(working_directory))
        return {
            "blocked": outcome.blocked,
            "block_reason": outcome.block_reason,
            "stop": outcome.stop,
            "system_messages": list(outcome.system_messages),
            "additional_context": list(outcome.additional_context),
            "context_text": outcome.context_text,
        }
