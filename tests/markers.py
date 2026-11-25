"""Centralized pytest classification for legacy test modules.

New tests under tests/architecture, tests/integration, or tests/live inherit that
category. Elsewhere, use a module/function ``pytestmark`` to override ``unit``.
Keep slow opt-outs here when moving or adding expensive process/PTY tests.
"""

from __future__ import annotations

from pathlib import Path

INTEGRATION_FILES = frozenset(
    {
        "agent/test_interactive_iteration.py",
        "commands/test_stage10_headless_lifecycle.py",
        "commands/test_stage10_terminal_lifecycle.py",
        "commands/test_stage9_interactive.py",
        "commands/test_stage10_5_terminal_session_boundary.py",
        "ui/agent/test_stream_runtime_integration.py",
    }
)

# These files exercise a real CLI/process, a PTY, or slow end-to-end behavior.
# The `slow` marker is independent of the semantic category.
SLOW_FILES = frozenset(
    {
        "apis/test_lsp_process_diagnostics.py",
        "commands/test_interactive_cli_model_roundtrip.py",
        "commands/test_new_session_background_isolation_e2e.py",
        "commands/test_cli_tool_execution_e2e.py",
        "commands/test_subagent_model_routing_e2e.py",
        "commands/test_background_subagent_auto_resume_e2e.py",
        "commands/test_branch_detaches_old_background_work.py",
        "commands/test_sessions_restore_history_after_background_detach.py",
        "commands/test_headless_empty_sse_retry.py",
        "commands/test_standalone_onboarding.py",
        "composition/test_stage10_5_checkpoint52_click_entry.py",
        "composition/test_stage10_5_checkpoint53_headless_entry.py",
        "composition/test_stage10_5_checkpoint58_pptx_cycle.py",
        "composition/test_stage10_5_checkpoint59_docx_cycle.py",
        "composition/test_stage10_5_checkpoint60_process_boundary.py",
        "infrastructure/test_workspace.py",
        "infrastructure/test_workspace_finalization.py",
        "infrastructure/test_workspace_rollback.py",
        "integration/test_checkpoint89_cli_stream_tools.py",
        "integration/test_checkpoint90_mcp_sdk_stdio.py",
        "integration/test_stdio_process_lifecycle.py",
        "integration/test_checkpoint90_stream_side_effects.py",
        "integration/test_live_wire_contract.py",
        "integration/test_checkpoint93_terminal_e2e.py",
        "integration/test_checkpoint94_terminal_menu_interrupts.py",
        "integration/test_checkpoint95_working_live.py",
        "integration/test_process_interrupts.py",
        "integration/test_terminal_crash_recovery.py",
    }
)

# Some files mix lightweight tests and subprocess tests; only exclude the latter.
SLOW_TESTS = frozenset(
    {
        "agent/test_loop.py::test_stop_hook_limit_ends_round",
        "agent/test_loop.py::test_stop_hook_continuation_then_completion",
        "application/test_application_edge_contracts.py::test_sanitizer_import_orders",
        "commands/test_poll_contract.py::test_legacy_terminal_keys_submit_or_cancel_poll",
    }
)


def semantic_group(relative_path: Path) -> str:
    """Return one stable category for a test module."""
    path = relative_path.as_posix()
    directory = relative_path.parts[0]
    if directory == "live":
        return "live"
    if directory == "architecture":
        return "architecture"
    if directory in {"integration", "composition"} or path in INTEGRATION_FILES:
        return "integration"
    if directory == "commands" and relative_path.stem.endswith("_e2e"):
        return "integration"
    return "unit"


def is_slow(relative_path: Path, function_name: str) -> bool:
    path = relative_path.as_posix()
    return path in SLOW_FILES or f"{path}::{function_name}" in SLOW_TESTS
