"""Performance invariants for the terminal rendering hot paths."""
from pathlib import Path
from types import SimpleNamespace

from necli.infrastructure.configuration.ui import UiSettingsAdapter


def test_color_reads_reuse_base_configuration_and_defaults_are_isolated(tmp_path: Path, monkeypatch):
    general = SimpleNamespace(get=lambda *, key, default=None: default, set_value=lambda **kw: None)
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    original = settings._read
    base_reads = []

    def counting_read(*, file):
        if file.name == "base.toml":
            base_reads.append(file)
        return original(file=file)

    monkeypatch.setattr(settings, "_read", counting_read)
    initial = settings.get(key="colors")
    for _ in range(40):
        assert settings.get(key="colors") == initial
    assert len(base_reads) <= 3  # initialization and theme inheritance only

    defaults = settings.get(key="ui.defaults")
    defaults["colors"]["fg_primary"] = "mutated"
    assert settings.get(key="ui.defaults")["colors"]["fg_primary"] != "mutated"


def test_theme_setting_update_is_visible_on_next_read(tmp_path: Path):
    general = SimpleNamespace(get=lambda *, key, default=None: default, set_value=lambda **kw: None)
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    settings.set_value(key="colors.fg_primary", value="#123456")
    assert settings.get(key="colors.fg_primary") == "#123456"


def test_dynamic_ansi_renders_once_per_frame_and_refreshes_next_frame():
    from necli.interfaces.cli.ui.rendering import RichBridge
    from necli.interfaces.cli.ui.shell_output import ShellOutputMixin
    from rich.text import Text

    class Example(ShellOutputMixin):
        app = SimpleNamespace(render_counter=1)
        overlay = None
        _static_tail_blank = True
        _dyn_cache = None
        _dynamic_version = 0
        _dynamic = {}
        _dynamic_order = []
        bridge = RichBridge()

        def _width(self):
            return 80

        def _term_rows(self):
            return 24

        def _dynamic_row_budget(self):
            return 24

        def invalidate(self):
            pass

    instance = Example()
    calls = []

    def dynamic():
        calls.append(len(calls))
        return Text(f"frame {len(calls)}")

    instance.set_dynamic(key="working", renderable=dynamic)
    first = instance._dynamic_ansi()
    assert instance._dynamic_ansi() == first
    assert calls == [0]
    instance.app.render_counter += 1
    assert instance._dynamic_ansi() != first
    assert calls == [0, 1]
    instance.set_dynamic(key="working", renderable=lambda: Text("updated"))
    assert "updated" in instance._dynamic_ansi()


def test_streaming_markdown_preserves_all_blocks_across_partial_updates(monkeypatch):
    from io import StringIO
    from rich.console import Console
    from necli.interfaces.cli.ui.agent import stream_blocks

    source = (
        "# Heading\n\nA first paragraph.\n\n"
        "- one\n- two\n\n- three\n\n"
        "```python\nprint('hello')\n```\n\n"
        "The last paragraph, with **markdown**."
    )
    streamer = stream_blocks.BlockStreamer(console=Console(file=StringIO()))
    produced = []
    monkeypatch.setattr(streamer, "_print_block", lambda text=None, **kwargs: produced.append(kwargs["block_text"]))

    for i in range(1, len(source) + 1):
        streamer.update(full_text=source[:i])
    streamer.finalize()
    # A partially received list item must not make later text disappear.
    assert produced == [
        "# Heading", "A first paragraph.", "- one\n- two", "- three",
        "```python\nprint('hello')\n```", "The last paragraph, with **markdown**.",
    ]



def test_syntax_theme_cached_but_refreshes_after_theme_update(tmp_path):
    from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
    from necli.interfaces.cli.ui.syntax import syntax_theme

    general = SimpleNamespace(get=lambda *, key, default=None: default, set_value=lambda **kw: None)
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    with use_ui_settings(settings=settings):
        first = syntax_theme()
        assert syntax_theme() is first
        settings.set_value(key="syntax.background", value="#102030")
        assert syntax_theme() is not first


def test_async_history_replay_matches_sync_and_yields_to_ui(monkeypatch, tmp_path):
    import asyncio
    from necli.interfaces.cli.ui.agent import replay as history
    from necli.interfaces.cli.ui.agent.render_store import RenderStore
    from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings

    general = SimpleNamespace(get=lambda *, key, default=None: default, set_value=lambda **kw: None)
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    store = RenderStore()
    for i in range(25):
        store.add_user(text=f"question {i}")
        store.add_assistant_block(text=f"Answer number {i}.")

    parts = []
    # Intercept after the real scoped sink, preserving ANSI output ordering.
    monkeypatch.setattr(history, "get_shell", lambda: SimpleNamespace(
        bridge=SimpleNamespace(color_system="truecolor"),
        print_static_raw=lambda *, text: parts.append(text),
    ))
    with use_ui_settings(settings=settings):
        history.replay(store)
    expected = "".join(parts)
    parts.clear()
    steps = []

    async def pulse():
        await asyncio.sleep(0)
        steps.append("other task ran")

    async def run():
        with use_ui_settings(settings=settings):
            peer = asyncio.create_task(pulse())
            await history.replay_async(store, batch_size=2)
            await peer

    asyncio.run(run())
    assert steps == ["other task ran"]
    assert len(parts) > 2
    # Chunked rendering must preserve content and ordering exactly.
    from rich.text import Text
    output = Text.from_ansi("".join(parts)).plain
    for i in range(25):
        assert output.count(f"question {i} ") == 1
        assert output.count(f"Answer number {i}.") == 1
        assert output.index(f"question {i} ") < output.index(f"Answer number {i}.")
    assert "".join(parts) == expected
