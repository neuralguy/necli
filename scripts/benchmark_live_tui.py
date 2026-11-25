from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from rich.console import Console

from necli.application.agent import stream_parser
from necli.core.models.agent_events import NativeToolProgress
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.agent import stream_blocks, stream_projection, stream_view
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.rendering import RichBridge


def _load_baseline(revision: str):
    """Import the comparison implementations from Git without modifying the checkout"""
    originals = {}

    for current in (stream_parser, stream_blocks, stream_view, stream_projection):
        module = ModuleType(name=current.__name__)
        path = Path(current.__file__).relative_to(Path.cwd())
        source = subprocess.check_output(args=["git", "show", f"{revision}:{path.as_posix()}"])

        with patch.dict(in_dict=sys.modules, values={**originals, current.__name__: module}):
            exec(compile(source, str(path), "exec"), module.__dict__)

        originals[current.__name__] = module

    return SimpleNamespace(
        parser=originals[stream_parser.__name__],
        blocks=originals[stream_blocks.__name__], view=originals[stream_view.__name__],
        projection=originals[stream_projection.__name__],
    )


def _prefixes(text: str, step: int) -> list[str]:
    """Build identical cumulative inputs for both implementations"""
    return [text[:stop] for stop in range(step, len(text), step)] + [text]


def _block_stream(module):
    """Discard scrollback rendering so delta timings isolate parsing and bookkeeping"""
    stream = module.BlockStreamer(console=Console(width=80))
    stream._print_block = lambda **kwargs: None
    return stream


def _projection(module):
    """Use real stream projection without scheduling terminal redraws"""
    return module.StreamProjection(projection=SimpleNamespace(
        context=None, expanded_preview=False, latex_converter=None, render_store=RenderStore(),
    ))


def _check_blocks(old, new) -> None:
    """Compare exact emitted and active content after each cleaned snapshot and on finalize"""
    fixtures = [
        ["Lead\n\n- first\n\n\n- second", "\n\n-", " third", "\n\nAfter"],
        ["Lead\n\n``", "`python\nline\n", "``", "`", "\n\nAfter"],
        ["Lead\n\nPlan [1/2", "]", "\n\nAfter", "\n\n\nDone"],
        list("# Intro\n\n1. First\n\n2. Second\n\n~~~py\nline\n~~~\n\nFinal"),
    ]

    for deltas in fixtures:
        a = _block_stream(module=old.blocks)
        b = _block_stream(module=new.blocks)
        a_printed = []
        b_printed = []
        a._print_block = lambda *, block_text, is_first, printed=a_printed: printed.append((block_text, is_first))
        b._print_block = lambda *, block_text, is_first, printed=b_printed: printed.append((block_text, is_first))
        text = ""

        for delta in deltas:
            text += delta
            display = new.parser._clean_display_text(text=text)
            assert display == old.parser._clean_display_text(text=text), text
            a.update(full_text=display)
            b.update(full_text=display)
            assert a_printed == b_printed, text

            if b._active is None:
                assert a._active_text == "", text
            else:
                source, span = b._active
                assert a._active_text == span.text(source=source), text

        a.finalize()
        b.finalize()
        assert a_printed == b_printed


def _check_arguments(old, new) -> None:
    """Compare decoded prefixes at every possible cut through escaped values"""
    value = 'start\nnext🚀\t"quoted"\\end'

    for key, argument in [("command", value), ("queries", ["first", value, "third", "extra"])]:
        body = json.dumps(obj={key: argument})
        preview = new.view.ToolArgumentPreview()

        for prefix in _prefixes(text=body, step=1):
            preview.update(body=prefix)
            assert old.view._partial_json_argument(body=prefix, key=key) == new.view._partial_json_argument(preview=preview, key=key), prefix


def _measure(operation) -> float:
    """Report elapsed milliseconds for a timed operation or its frame-only measurements"""
    start = perf_counter()
    elapsed = operation()

    if elapsed is None:
        elapsed = perf_counter() - start

    return elapsed * 1000


def _markdown_deltas(modules, inputs: list[str], clean: bool) -> None:
    """Feed accumulated snapshots without drawing frames"""
    stream = _block_stream(module=modules.blocks)

    for text in inputs:
        if clean:
            text = modules.parser._clean_display_text(text=text)

        stream.update(full_text=text)


def _markdown_frames(modules, text: str, frames: int, refresh: bool) -> float:
    """Measure the ANSI frame path either with a warm cache or with a redraw due"""
    stream = _block_stream(module=modules.blocks)
    stream.update(full_text=text)
    stream._live_renderable()
    elapsed = 0.0

    for index in range(frames):
        if refresh:
            stream.update(full_text=f"{text}{index}")
            stream._live_rendered_at = 0.0

        start = perf_counter()
        stream._live_renderable()
        elapsed += perf_counter() - start

    return elapsed


def _argument_deltas(modules, inputs: list[str], baseline: bool) -> None:
    """Measure argument extraction without formatting the preview or drawing frames"""
    if baseline:
        for body in inputs:
            modules.view._partial_json_argument(body=body, key="command")
    else:
        preview = modules.view.ToolArgumentPreview()

        for body in inputs:
            preview.update(body=body)
            modules.view._partial_json_argument(preview=preview, key="command")


def _content_frames(modules, text: str, frames: int, tool: bool, changing: list[str] | None = None) -> float:
    """Render real ANSI frames with unchanged or freshly updated content"""
    stream = _projection(module=modules.projection)
    bridge = RichBridge()

    if tool:
        stream.emit(event=NativeToolProgress(index=0, name="shell", arguments=text))
    else:
        stream.reasoning = text

    bridge.to_ansi(renderable=stream._live_renderable(), width=80)
    elapsed = 0.0

    for index in range(frames):
        stream.started_at = modules.projection.time.monotonic() - index * 0.15

        if changing is not None:
            stream.emit(event=NativeToolProgress(index=0, name="shell", arguments=changing[index]))

        start = perf_counter()
        bridge.to_ansi(renderable=stream._live_renderable(), width=80)
        elapsed += perf_counter() - start

    return elapsed


def main() -> None:
    """Verify stream parity and report old and new timings on the same workloads"""
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", help="Git revision containing the comparison implementation")
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    old = _load_baseline(revision=args.baseline)
    new = SimpleNamespace(parser=stream_parser, blocks=stream_blocks, view=stream_view, projection=stream_projection)
    paragraph = "A plain paragraph with **emphasis** and `inline code` throughout. " * 2200
    lines = ("- item with repeated text\n" * 12 + "\n") * 400
    updated = _prefixes(text=paragraph, step=256)
    listed = _prefixes(text=lines, step=256)
    argument = '{"command":"' + "echo hello world; " * 8000
    arguments = _prefixes(text=argument, step=256)
    escaped = _prefixes(text='{"command":"' + r"echo \uD83D\uDE80\n" * 2500, step=256)
    cases = [
        (f"Paragraph: {len(updated)} block updates", lambda m, _: _markdown_deltas(modules=m, inputs=updated, clean=False)),
        (f"Paragraph: {len(updated)} cleaned updates", lambda m, _: _markdown_deltas(modules=m, inputs=updated, clean=True)),
        (f"List: {len(listed)} block updates", lambda m, _: _markdown_deltas(modules=m, inputs=listed, clean=False)),
        ("Markdown: 500 cached frames", lambda m, _: _markdown_frames(modules=m, text=paragraph[:16000], frames=500, refresh=False)),
        ("Markdown: 12 due redraws", lambda m, _: _markdown_frames(modules=m, text=paragraph[:16000], frames=12, refresh=True)),
        (f"Shell: {len(arguments)} decoded updates", lambda m, baseline: _argument_deltas(modules=m, inputs=arguments, baseline=baseline)),
        (f"Escaped shell: {len(escaped)} decoded updates", lambda m, baseline: _argument_deltas(modules=m, inputs=escaped, baseline=baseline)),
        ("Shell: 150 unchanged ANSI frames", lambda m, _: _content_frames(modules=m, text=argument, frames=150, tool=True)),
        ("Shell: 150 changing ANSI frames", lambda m, _: _content_frames(modules=m, text="", frames=150, tool=True, changing=arguments[-150:])),
        ("Reasoning: 150 unchanged ANSI frames", lambda m, _: _content_frames(modules=m, text=paragraph[:16000], frames=150, tool=False)),
    ]

    with TemporaryDirectory() as directory:
        settings = UiSettingsAdapter(
            general=SimpleNamespace(get=lambda *, key, default=None: default),
            file=Path(directory) / "ui.toml",
        )

        with use_ui_settings(settings=settings):
            _check_blocks(old=old, new=new)
            _check_arguments(old=old, new=new)
            print(f"Parity: OK | median of {args.repeats} runs | milliseconds")

            for label, run in cases:
                run(old, True)
                run(new, False)
                before_samples = []
                after_samples = []

                for index in range(args.repeats):
                    pair = [(old, True, before_samples), (new, False, after_samples)]

                    if index % 2:
                        pair.reverse()

                    for modules, baseline, samples in pair:
                        samples.append(_measure(operation=lambda run=run, modules=modules, baseline=baseline: run(modules, baseline)))

                before = median(before_samples)
                after = median(after_samples)
                print(f"{label:42} {before:9.2f} -> {after:9.2f}   {before / after:7.2f}x", flush=True)


if __name__ == "__main__":
    main()
