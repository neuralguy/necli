import pytest

from necli.interfaces.cli.ui.agent.tool_view import _compact_preview_content


@pytest.mark.parametrize(argnames="roles", argvalues=[[], ["scout"], ["implement"], ["verify"], ["scout", "implement", "verify"], ["implement", "implement"]])
def test_phase_summary_includes_only_positive_role_counts(roles, bound_ui_settings):
    """Retain scheduled role counts without showing roles absent from the phase"""
    rows = _compact_preview_content(tool_name="subagent", args={"phases": [{"name": "work", "tasks": [{"role": role} for role in roles]}]}, result=None)
    text = rows[0].plain
    separator = bound_ui_settings.get(key="symbols.separator")
    counts = [int(part[:-1]) for part in text.split(separator)[1:]]
    expected = []

    for role in ("scout", "implement", "verify"):
        count = roles.count(role)

        if count > 0:
            expected.append(count)

    assert counts == expected
    assert len(rows) == 1
