import json
import re
from types import SimpleNamespace

from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.mode import AgentMode
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.resources.prompts import base


def test_prompt_examples_follow_effective_contract():
    """Check both prompt examples against their actual model tool schema"""
    catalog = RegistryToolCatalog(registry=create_builtin_tool_registry(), settings=SimpleNamespace(get=lambda *, key, default=None: default))
    agent = next(tool for tool in catalog.descriptors(mode=AgentMode.AGENT) if tool.name == "subagent")
    swarm = next(tool for tool in catalog.descriptors(mode=AgentMode.SWARM) if tool.name == "workflow")
    agent_example = next(json.loads(s=line) for line in base.SUBAGENTS_AGENT.splitlines() if line.startswith("{"))
    code, reference = re.search(r"```python\n(.*?)```\nThen call workflow with (\{[^\n]+\})", base.SUBAGENTS_SWARM, re.DOTALL).groups()
    compile(code, "workflow example", "exec")
    assert validate_and_normalize(tool_name="subagent", args=agent_example, descriptor=agent)[1] is None
    assert validate_and_normalize(tool_name="workflow", args=json.loads(s=reference), descriptor=swarm)[1] is None


def test_delegation_arguments_are_disjoint():
    """Neither public delegation accepts the old phases or external workflow inputs"""
    catalog = RegistryToolCatalog(registry=create_builtin_tool_registry(), settings=SimpleNamespace(get=lambda *, key, default=None: default))
    agent = next(tool for tool in catalog.descriptors(mode=AgentMode.AGENT) if tool.name == "subagent")
    swarm = next(tool for tool in catalog.descriptors(mode=AgentMode.SWARM) if tool.name == "workflow")
    _, agent_error = validate_and_normalize(tool_name="subagent", args={"label": "work", "prompt": "work", "phases": []}, descriptor=agent)
    _, swarm_error = validate_and_normalize(tool_name="workflow", args={"workflow": "workflow.py", "inputs": {}}, descriptor=swarm)
    assert "'phases' was unexpected" in agent_error
    assert "'inputs' was unexpected" in swarm_error
