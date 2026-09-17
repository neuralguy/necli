"""Exports the subagent orchestration dependencies.

Classes:
    SubagentTask - Describes a subagent task accepted by the orchestrator
    SubagentResult - Records a completed subagent outcome
    SubagentOrchestrator - Coordinates subagent runs with default collaborators

Functions:
    format_subagent_results - Formats completed subagent results for the main agent
"""

from agent.subagents.format import format_subagent_results as format_subagent_results
from agent.subagents.models import SubagentResult as SubagentResult
from agent.subagents.models import SubagentTask as SubagentTask
from agent.subagents.orchestrator import SubagentOrchestrator as SubagentOrchestrator
