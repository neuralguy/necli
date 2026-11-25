import click

from necli.interfaces.shared.formatting import format_tokens
from necli.core.models.tools import ToolResult
from necli.interfaces.shared.localization import format_duration


def emit_tool_progress(*, name: str, detail: str, result: ToolResult) -> None:
    """Emit compact tool progress to standard error"""
    line = f"· {name}"

    if detail:
        line += f" {detail}"

    if result.status == "ok":
        line += " ✓"
    else:
        error = " ".join(str(result.output or "").split())[:160]
        line += " ✗"

        if error:
            line += f": {error}"

    click.echo(line, err=True)


def summary_line(*, duration: float, model_calls: int, tool_calls: int, input_tokens: int, output_tokens: int, cache_read_tokens: int) -> str:
    """Format duration and token usage for one run"""
    return (
        f"✓ Worked {format_duration(seconds=duration)} "
        f"⎿ {model_calls}⟳ · {tool_calls}⚒︎ · "
        f"♻{format_tokens(tokens=cache_read_tokens)} "
        f"↑{format_tokens(tokens=input_tokens - cache_read_tokens)} ↓{format_tokens(tokens=output_tokens)}"
    )
