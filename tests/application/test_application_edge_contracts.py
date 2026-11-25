import subprocess
import sys
from dataclasses import FrozenInstanceError

import pytest

from necli.application.agent.file_changes import diff_file_states, format_changes_block
from necli.application.prompts.builder import PromptBuilder
from necli.core.models.agent import AgentMode
from necli.core.models.prompts import PromptContext, PromptTemplates


def test_external_file_changes_exclude_agent_writes_and_sort_by_operation():
    """Keep tracked changes and suppress agent-owned writes"""
    changes = diff_file_states(
        old={"gone": (1.0, 3), "new": None, "edited": (1.0, 2), "own": (1.0, 1)},
        new={"gone": None, "new": (2.0, 4), "edited": (2.0, 5), "own": (2.0, 1)},
        own_paths={"./own"},
    )
    assert [(change.op, change.path, change.size) for change in changes] == [
        ("deleted", "gone", 3),
        ("created", "new", 4),
        ("modified", "edited", 5),
    ]
    text = format_changes_block(changes=changes)
    assert text.index("gone") < text.index("edited") < text.index("new")
    assert "own" not in text
    assert format_changes_block(changes=[]) == ""


def test_prompt_builder_uses_immutable_explicit_templates_and_context():
    """Render supplied templates without resource defaults"""
    templates = PromptTemplates(
        role="role",
        role_enforcement="enforce",
        base="{externals}",
        mode_planning="plan",
        subagents_swarm="swarm",
        subagents_agent="guide",
    )

    with pytest.raises(expected_exception=FrozenInstanceError):
        templates.role = "changed"

    with pytest.raises(expected_exception=TypeError):
        PromptBuilder()

    builder = PromptBuilder(templates=templates)
    text = builder.build(
        context=PromptContext(mode=AgentMode.PLANNING, working_directory="/workspace")
    )
    assert text.startswith("role\n\nenforce")
    assert "plan" in text
    assert "guide" not in text
    assert "/workspace" in text
    assert "guide" not in builder.build(context=PromptContext(for_subagent=True))


@pytest.mark.parametrize(
    argnames="first",
    argvalues=["necli.application.agent.sanitizer", "necli.application.agent.stream_parser"],
)
def test_sanitizer_import_orders(first):
    """Import either cycle entry and sanitize through the real function"""
    result = subprocess.run(
        args=[
            sys.executable,
            "-c",
            f"import {first}; from necli.application.agent.sanitizer import sanitize_response; assert sanitize_response(text='*resume*hello') == 'hello'",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
