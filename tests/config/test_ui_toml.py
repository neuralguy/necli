import asyncio
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
import tomlkit
from rich import box
from rich.console import Console
from rich.text import Text

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent.subagent_read_model import ToolEvent
from necli.interfaces.cli.ui.agent.tool_renderer import tasks_preview
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.persistence.atomic import atomic_write_text
from necli.interfaces.cli.commands.menus import settings as settings_menu
from necli.interfaces.cli.commands.menus import themes
from necli.interfaces.cli.commands.menus import permissions as permissions_menu
from necli.interfaces.cli.commands.menus.tools import _tool_item
from necli.interfaces.cli.commands.menus._style import CardMenu, facts_line
from necli.interfaces.cli.commands.menus.help import _help_sections
from necli.interfaces.cli.ui.overlays import clip, input_line, paint, row, strip_ansi
from necli.interfaces.cli.ui.configuration.themes import ansi_style
from necli.interfaces.cli.ui.text_layout import clip_left_visible, clip_visible
from necli.interfaces.cli.ui.formatting import progress_bar
from necli.interfaces.cli.ui.agent.markdown import ResponseTable
from necli.interfaces.cli.ui.agent.markdown import ResponseMarkdown, ThoughtMarkdown
from necli.interfaces.cli.ui.agent.renderer_primitives import create_background_row
from necli.interfaces.cli.ui.agent.working_view import WorkingRound
from necli.interfaces.cli.ui.agent.subagent_renderer import SubagentRenderer
from necli.interfaces.cli.ui.agent.tool_renderer import format_tool_tokens
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.agent.plan_view import render_plan_panel
from necli.core.models.planning import Plan
from necli.interfaces.cli.ui.agent.tool_view import tool_display
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.syntax import highlight_lines
from necli.interfaces.shared.localization import Localization
from tests.ui.test_themes import MemorySettings


def test_defaults_migration_and_comment_preserving_write(tmp_path: Path) -> None:
    """Migrate the legacy palette and UI settings while retaining JSON as a backup"""
    legacy = tmp_path / "ui.json"
    legacy.write_text(data='{"limits":{"max_width":120},"diff_colors":{"bg_add":null},"subagent":{"max_concurrency":3}}', encoding="utf-8")
    general = MemorySettings()
    general.values.update({"theme": "necli", "theme_custom": {"accent": "#123456"}})
    adapter = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    assert adapter.get(key="limits.max_width") == 120
    assert adapter.get(key="colors.accent") == "#123456"
    assert adapter.get(key="subagent.max_concurrency") == 3
    assert legacy.exists()
    file = tmp_path / "ui.toml"
    file.write_text(data=file.read_text(encoding="utf-8") + "\n# Keep this explanation\n", encoding="utf-8")
    adapter.set_value(key="extend", value="builtin:themes/necli.toml")
    assert "# Keep this explanation" in file.read_text(encoding="utf-8")
    assert adapter.get(key="colors.accent") == "#123456"
    assert "symbols" not in tomlkit.parse(string=file.read_text(encoding="utf-8"))


def test_relative_parent_arrays_and_external_edits(tmp_path: Path) -> None:
    """Resolve parent paths from their documents and replace animation arrays"""
    directory = tmp_path / "themes"
    directory.mkdir()
    parent = directory / "custom.toml"
    parent.write_text(data='extend = "builtin:themes/necli.toml"\n[spinner]\nframes = ["a", "b"]\n', encoding="utf-8")
    file = tmp_path / "ui.toml"
    file.write_text(data='extend = "themes/custom.toml"\n[spinner]\nframes = ["x"]\n', encoding="utf-8")
    adapter = UiSettingsAdapter(general=MemorySettings(), file=file)
    assert adapter.get(key="spinner.frames") == ["x"]
    assert adapter.get(key="colors.success") == "#a4d884"
    parent.write_text(data='extend = "builtin:themes/necli.toml"\n[colors]\nsuccess = "#a6e22e"\n', encoding="utf-8")
    assert adapter.get(key="colors.success") == "#a6e22e"


@pytest.mark.parametrize("content", [
    'extend = ["builtin:themes/necli.toml"]',
    'extend = "ui.toml"',
    'extend = "missing.toml"',
    'extend = "builtin:themes/necli.toml"\n[limits]\nmax_wdith = 12',
    'extend = "builtin:themes/necli.toml"\n[colors]\naccent = "not-a-color"',
    'extend = "builtin:themes/necli.toml"\n[spinner]\nframes = []',
    'extend = "builtin:themes/necli.toml"\n[terminal_styles]\nframe = "{missing}"',
    'extend = "builtin:themes/necli.toml"\n[borders]\nsubagent = "NOT_A_BOX"',
    'extend = "builtin:themes/necli.toml"\n[spinner]\nrich_name = "missing"',
    'extend = "builtin:themes/necli.toml"\n[animation]\nshimmer_radius = 0.0',
    'extend = "builtin:themes/necli.toml"\n[symbols]\nhorizontal = "wide"',
    'extend = "builtin:themes/necli.toml"\n[paddings]\nnotice = [1, 2, 3]',
    'extend = "builtin:themes/necli.toml"\n[paddings]\nnotice = [-1, 2]',
    'extend = "builtin:themes/necli.toml"\n[paddings]\nnotice = [true, false]',
    'extend = "builtin:themes/necli.toml"\n[styles]\nstrong = "not-a-style"',
    'extend = "builtin:themes/necli.toml"\n[animation]\npreview_brightness = []',
])
def test_invalid_documents_are_not_overwritten(tmp_path: Path, content: str) -> None:
    """Reject invalid inheritance and values without replacing user files"""
    file = tmp_path / "ui.toml"
    file.write_text(data=content, encoding="utf-8")
    adapter = UiSettingsAdapter(general=MemorySettings(), file=file)

    with pytest.raises((ValueError, FileNotFoundError)):
        adapter.set_value(key="limits.max_width", value=90)

    assert file.read_text(encoding="utf-8") == content


@pytest.mark.parametrize("theme", ["necli", "themes/re-zero"])
def test_actual_rendering_and_theme_menu(tmp_path: Path, monkeypatch, theme: str) -> None:
    """Exercise TOML through menu writes, prompt styles, Rich code and backgrounds"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    directory = tmp_path / "themes"
    directory.mkdir()
    (directory / "re-zero.toml").write_text(
        data='extend = "builtin:base.toml"\n[colors]\naccent = "#8bd5ff"\n', encoding="utf-8",
    )
    adapter.set_value(key="colors.bg_thinking", value="#123456")
    adapter.set_value(key="tools.shell.emoji", value=">")
    ui = UiDependencies(settings=adapter, localization=Localization(settings=adapter), display=SimpleNamespace())

    async def pick(**kwargs):
        """Select the requested palette from the real theme menu"""
        return next(index for index, item in enumerate(kwargs["items"]) if item["label"] == theme)

    monkeypatch.setattr(target=themes, name="card_menu", value=pick)
    asyncio.run(main=themes.themes_interactive(services=SimpleNamespace(settings=adapter), ui=ui, shell=SimpleNamespace()))
    output = StringIO()
    console = Console(file=output, force_terminal=True, color_system="truecolor", width=60)

    with use_ui_settings(settings=adapter):
        assert highlight_lines(lines=["x = 1"], lexer="python")[0].plain == "x = 1"
        assert tool_display(tool_name="shell")[0] == "> Shell"
        assert tool_display(tool_name="custom")[0].endswith("Custom")
        console.print(ResponseMarkdown(markup="```python\nx = 1\n```"))
        console.print(create_background_row(prefix=Text(), text=Text(text="reasoning"), width=20, console=console))
        shell = Shell(
            working_dir=str(tmp_path), ui=ui, slash_commands=[],
            history_path=tmp_path / "history", log_debug=lambda *args, **kwargs: None,
            log_warning=lambda *args, **kwargs: None, atomic_write=atomic_write_text,
        )
        assert shell._style()
        assert shell._prompt_fragments()
        assert len(shell._style().style_rules) > 10

    assert "x" in output.getvalue()
    assert "reasoning" in output.getvalue()
    assert "18;52;86" in output.getvalue()
    if theme.startswith("themes/"):
        reference = f"{theme}.toml"
    else:
        reference = f"builtin:themes/{theme}.toml"

    assert adapter.get(key="extend") == reference
    restored = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    assert restored.get(key="extend") == reference
    assert restored.get(key="colors.accent") == adapter.get(key="colors.accent")
    assert adapter.get(key="tools.shell.emoji") == ">"


@pytest.mark.parametrize("renderer", [ResponseMarkdown, ThoughtMarkdown])
@pytest.mark.parametrize("markup", ["before `code` after", "| Value |\n| --- |\n| `code` |"])
@pytest.mark.parametrize("code_style", ["#abcdef", "#abcdef on #654321"])
def test_inline_code_uses_configured_style(
    tmp_path: Path, renderer, markup: str, code_style: str,
) -> None:
    """Render inline code in answers, thoughts and tables without a forced black background"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    adapter.set_value(key="styles.inline_code", value=code_style)
    console = Console(file=StringIO(), force_terminal=True, color_system="truecolor", width=60)
    original_style = console.get_style(name="markdown.code")

    with use_ui_settings(settings=adapter):
        rendered = list(console.render(renderable=renderer(markup=markup, style="on #123456")))

    code_segments = [segment for segment in rendered if segment.text == "code"]
    assert code_segments

    if " on " in code_style:
        expected_background = "#654321"
    else:
        expected_background = "#123456"

    for segment in code_segments:
        if renderer is ThoughtMarkdown:
            assert segment.style.color.triplet.hex == adapter.get(key="styles.secondary")
        else:
            assert segment.style.color.triplet.hex == "#abcdef"

        assert segment.style.bgcolor.triplet.hex == expected_background

    assert console.get_style(name="markdown.code") == original_style


def test_permission_detail_actions_render_without_duplicate_icons(tmp_path: Path, monkeypatch) -> None:
    """Render each permission action with its label symbol only"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=adapter, localization=Localization(settings=adapter), display=SimpleNamespace())
    shell = Shell(working_dir=str(tmp_path), ui=ui, slash_commands=[], history_path=tmp_path / "history", log_debug=lambda *args, **kwargs: None, log_warning=lambda *args, **kwargs: None, atomic_write=atomic_write_text)
    permissions = SimpleNamespace(get_decision=lambda **kwargs: "ask", get_scope=lambda **kwargs: None)

    async def render_menu(**kwargs):
        """Render the menu passed by the permission editor"""
        output = strip_ansi(s=CardMenu(items=kwargs["items"], shell=shell, ui=ui, title=kwargs["title"]).render(width=100))

        for item in kwargs["items"]:
            line = next(line for line in output.splitlines() if item["label"] in line)
            assert line.count("✓") + line.count("✗") + line.count("↻") == 1
            assert "•" not in line

        return None

    monkeypatch.setattr(target=permissions_menu, name="card_menu", value=render_menu)

    with use_ui_settings(settings=adapter):
        asyncio.run(main=permissions_menu._tool_detail_menu(tool="read", permissions=permissions, shell=shell, ui=ui))


def test_permission_catalog_bulk_actions_align_with_tools(tmp_path: Path, monkeypatch) -> None:
    """Render a blank separator and align bulk action symbols with tool icons"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=adapter, localization=Localization(settings=adapter), display=SimpleNamespace())
    shell = Shell(working_dir=str(tmp_path), ui=ui, slash_commands=[], history_path=tmp_path / "history", log_debug=lambda *args, **kwargs: None, log_warning=lambda *args, **kwargs: None, atomic_write=atomic_write_text)
    permissions = SimpleNamespace(get_decision=lambda **kwargs: "ask", get_scope=lambda **kwargs: None)
    services = SimpleNamespace(tools=SimpleNamespace(list_tools=lambda: [{"name": "read"}]))

    async def render_menu(**kwargs):
        """Render the catalog passed by the permissions menu"""
        items = kwargs["items"]
        assert items[1] == {"skip": True}
        output = strip_ansi(s=CardMenu(items=items, shell=shell, ui=ui, title=kwargs["title"], catalog=True).render(width=100))
        lines = output.splitlines()
        tool_line = next(line for line in lines if "read" in line)

        for item in items[2:]:
            line = next(line for line in lines if item["label"] in line)
            assert line.index(item["icon"]) == tool_line.index(items[0]["icon"])

        return None

    monkeypatch.setattr(target=permissions_menu, name="card_menu", value=render_menu)

    with use_ui_settings(settings=adapter):
        asyncio.run(main=permissions_menu.permissions_interactive(permissions=permissions, services=services, shell=shell, ui=ui))


def test_visual_overrides_reach_menus_input_and_panels(tmp_path: Path) -> None:
    """Render configured menu symbols, input surfaces, separators and panel borders"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    adapter.set_value(key="menu_icons.enabled", value="E")
    adapter.set_value(key="menu_icons.disabled", value="D")
    adapter.set_value(key="menu_icons.search", value="S")
    adapter.set_value(key="symbols.input_edge", value="|")
    adapter.set_value(key="symbols.input_cursor", value="!")
    adapter.set_value(key="symbols.horizontal", value="=")
    adapter.set_value(key="symbols.mode_agent", value="Agent")
    adapter.set_value(key="borders.markdown_table", value="ROUNDED")
    adapter.set_value(key="paddings.markdown_table", value=[1, 2])
    ui = UiDependencies(settings=adapter, localization=Localization(settings=adapter), display=SimpleNamespace())
    tool = {"name": "shell", "enabled": True, "description": "Run"}
    assert _tool_item(tool=tool, ui=ui)["icon"] == "E"
    tool["enabled"] = False
    assert _tool_item(tool=tool, ui=ui)["icon"] == "D"

    with use_ui_settings(settings=adapter):
        line = strip_ansi(s=input_line(value="x", width=30, settings=adapter))
        assert "| S x!" in line
        table = next(ResponseTable().__rich_console__(console=Console(), options=Console().options))
        assert table.box is box.ROUNDED
        assert table.padding == (1, 2, 1, 2)
        shell = Shell(
            working_dir=str(tmp_path), ui=ui, slash_commands=[],
            history_path=tmp_path / "history", log_debug=lambda *args, **kwargs: None,
            log_warning=lambda *args, **kwargs: None, atomic_write=atomic_write_text,
        )
        assert shell._mode_prompt() == "Agent"
        assert set(shell._line_fragments()[0][1]) == {"="}
        assert all(section.icon for section in _help_sections(localization=ui.localization))
        menu = CardMenu(items=[_tool_item(tool=tool, ui=ui)], shell=shell, ui=ui, title="Tools")
        assert "D" in strip_ansi(s=menu.render(width=60))
        projection = CliAgentProjection(render_store=RenderStore())
        projection.context = SimpleNamespace(silent_console=True, interrupt_level=0, hard_interrupted=False)
        working = WorkingRound(projection=projection, model="model", index=1)
        working.update_stream(text="response")
        plan = Plan(goal="configured plan")
        plan.set_steps(steps=[{"title": "step"}])

        for width in (24, 100):
            output = StringIO()
            console = Console(file=output, width=width)
            console.print(working.render())
            working.mark_waiting()
            console.print(working.render())
            console.print(working.render(final=True))
            console.print(render_plan_panel(plan=plan, ui=ui))
            assert "Waiting" in output.getvalue()
            assert "Plan" in output.getvalue()


def test_ansi_and_clipping_overrides(tmp_path: Path) -> None:
    """Apply local styles and clipping markers through actual rendering primitives"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    adapter.set_value(key="styles.strong", value="italic")
    adapter.set_value(key="styles.secondary", value="underline")
    adapter.set_value(key="symbols.ellipsis", value="~")
    adapter.set_value(key="symbols.progress_filled", value="#")
    adapter.set_value(key="symbols.progress_empty", value="-")
    adapter.set_value(key="limits.progress_bar_width", value=4)

    with use_ui_settings(settings=adapter):
        assert ansi_style(name="strong") == "\x1b[3m"
        assert ansi_style(name="secondary") == "\x1b[4m"
        assert "\x1b[3m" in paint(text="title", bold=True)
        assert "\x1b[4m" in paint(text="hint", dim=True)
        assert "\x1b[1m" not in row(label="title", selected=True, settings=adapter)
        assert strip_ansi(s=clip(s="abcdef", width=4)) == "abc~"
        assert clip_visible(s="abcdef", width=4) == "abc~"
        assert clip_left_visible(s="abcdef", width=4) == "~def"
        assert clip_visible(s="abcdef", width=2, tail="") == "ab"
        assert "##" in progress_bar(current=1, total=2)
        assert "--" in progress_bar(current=1, total=2)


def test_configured_tool_metrics_and_subagent_separators(tmp_path: Path) -> None:
    """Use inherited symbols in tool and subagent presentation"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    adapter.set_value(key="symbols.input_tokens", value="IN")
    adapter.set_value(key="symbols.output_tokens", value="OUT")
    adapter.set_value(key="symbols.cache_tokens", value="CACHE")
    adapter.set_value(key="symbols.separator", value=" ~ ")
    adapter.set_value(key="tools.shell.emoji", value="@")
    ui = UiDependencies(
        settings=adapter,
        localization=Localization(settings=adapter),
        display=SimpleNamespace(),
    )
    counter = SimpleNamespace(count=lambda *, text: len(text))
    result = ToolResult(name="shell", status="ok", output="abc")
    call = ToolCall(command="ls", tool_name="shell", args={"command": "ls"})
    metrics = format_tool_tokens(call=call, result=result, token_counter=counter, ui=ui)
    assert metrics.startswith(" IN3 OUT")

    with use_ui_settings(settings=adapter):
        buffer = SimpleNamespace(
            status="done",
            label="Worker",
            index=0,
            phase="implementation",
            preset="",
            role="IMPLEMENT",
            model_label="model",
            depends_on=[],
            iteration=2,
            files_changed=3,
            cache_read_tokens=0,
            input_tokens=0,
            output_tokens=0,
        )
        renderer = SubagentRenderer(buffer=buffer)
        assert " ~ " in renderer.head_left().plain
        assert renderer.token_metrics().startswith("CACHE0 IN0 OUT0")
        assert "done ~ 2 iter ~ 3 files" == renderer.action_line().plain
        assert facts_line("first", "second", ui=ui) == "first ~ second"
        buffer.tool_events = [ToolEvent(tool_name="shell", command="ls", status="done")]
        assert "@" in renderer.emoji_trail(budget=12).plain
        adapter.set_value(key="language", value="ru")
        tasks = ToolResult(name="tasks", status="ok", output="", data={"shell_jobs": [], "subagent_runs": []})
        assert "Подходящих задач нет" in tasks_preview(result=tasks, expanded=False, ui=ui)[0].plain
        adapter.set_value(key="language", value="en")

        projection = CliAgentProjection(render_store=RenderStore())
        projection.context = SimpleNamespace(
            silent_console=True, interrupt_level=0, hard_interrupted=False
        )
        working = WorkingRound(projection=projection, model="model", index=0)
        working.begin_call(name="shell", detail="first")
        adapter.set_value(key="symbols.separator", value=" <> ")
        working.finish_call(name="shell")
        assert working.active_calls == []


def test_ui_menu_has_no_fine_tuning_entry(tmp_path: Path, monkeypatch) -> None:
    """Keep only the existing high-level interface actions"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=adapter, localization=Localization(settings=adapter), display=SimpleNamespace())

    opened = []

    async def select_themes(**kwargs):
        """Select the theme entry and then cancel the menu"""
        if not opened:
            return next(
                index for index, item in enumerate(kwargs["items"])
                if item["label"] == ui.localization.t(key="themes.title")
            )
        return None

    async def open_themes(**kwargs):
        """Record dispatch to the selected theme action"""
        opened.append(kwargs["services"].settings)

    monkeypatch.setattr(target=settings_menu, name="card_menu", value=select_themes)
    monkeypatch.setattr(target=settings_menu, name="themes_interactive", value=open_themes)
    asyncio.run(main=settings_menu.settings_interactive(
        action="ui", services=SimpleNamespace(settings=adapter), ui=ui, shell=SimpleNamespace(),
        user_prompts=None, notifications=None, open_insights=None,
    ))
    assert opened == [adapter]
