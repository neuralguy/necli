import pytest

from necli.core.models.tools import ToolResult
from necli.interfaces.telegram.bridge import _line_stats
from necli.interfaces.telegram.event_mirror import line_stats


@pytest.mark.parametrize("formatter", [line_stats, _line_stats])
@pytest.mark.parametrize(
    "changed,added,removed,expected",
    [
        (0, 0, 0, ""),
        (2, 0, 0, " · ~2"),
        (0, 3, 0, " · +3"),
        (0, 0, 4, " · -4"),
        (2, 3, 4, " · ~2 +3 -4"),
    ],
)
def test_patch_summary_omits_zero_counts(*, formatter, changed, added, removed, expected):
    """Show only nonzero patch counts in tool messages and task status summaries"""
    result = ToolResult(
        name="patch_file", status="ok", output="patched",
        data={"changed_lines": changed, "added_lines": added, "removed_lines": removed},
    )
    assert formatter(result=result) == expected
