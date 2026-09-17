"""Format notices sent to the model when the user switches mode

Functions:
    build_mode_switch_notice - Formats the notice for a new agent mode
"""


def build_mode_switch_notice(mode: str) -> str:
    """Format the notice for a new agent mode"""
    if mode == "planning":
        return (
            "[SYSTEM: Switched to PLANNING mode. Read-only tools only, write and execute are "
            "blocked. See the PLANNING MODE section in the system prompt]"
        )

    if mode == "swarm":
        return (
            "[SYSTEM: Switched to SWARM mode, an orchestrator-only long-running mode. Delegate "
            "implementation, debugging, testing, and verification to subagents. See the SWARM "
            "MODE section in the system prompt]"
        )

    return (
        "[SYSTEM: Switched to AGENT mode. All tools are available again. See the AGENT MODE "
        "section in the system prompt]"
    )
