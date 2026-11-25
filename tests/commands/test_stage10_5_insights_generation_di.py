import asyncio
from types import SimpleNamespace

import pytest

from necli.bootstrap.insights import bind_insights_generation
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus import insights as presentation
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, lang="en"):
        self.values = {"language": lang}

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


class Shell:
    def __init__(self):
        self.out = []

    def print_static(self, *, renderable):
        self.out.append(renderable)

    def ensure_static_blank(self):
        pass

    def clear_dynamic(self, *, key):
        self.out.append(("clear", key))


class Indicator:
    def __init__(self, *, key, title, shell, ui):
        self.shell = shell
        self.stages = []

    def start(self):
        self.shell.out.append("start")

    def update(self, stage):
        self.stages.append(stage)
        self.shell.out.append(stage)

    def finish(self):
        self.shell.out.append("finish")


def deps(*, tmp_path, lang="en"):
    settings = UiSettingsAdapter(general=Settings(lang), file=tmp_path / "ui.toml")
    return UiDependencies(
        settings=settings, localization=Localization(settings=settings), display=SimpleNamespace()
    )


def test_composed_generation_writes_to_the_owned_directory(tmp_path):
    directory = tmp_path / "reports"
    ui = deps(tmp_path=tmp_path, lang="ru")
    analyzed = []
    stages = []

    class Sessions:
        def list_sessions(self, *, limit):
            """Return a sample session for analysis"""
            return [{"id": "session", "title": "sample"}]

        def load(self, *, session_id):
            """Return an empty session"""
            return SimpleNamespace(messages=[])

    async def analyze(prompt, schema):
        """Record the analysis request and return a sample response"""
        analyzed.append((prompt, schema))
        return '{"overview": "sample"}'

    generate = bind_insights_generation(
        sessions=Sessions(),
        analyze=analyze,
        report_directory=directory,
        ui=ui,
    )
    result = asyncio.run(generate(on_progress=stages.append))
    assert result["report_path"].parent == directory
    assert result["report_path"].read_text(encoding="utf-8").startswith("<!DOCTYPE html")
    assert analyzed[0][1]["type"] == "object"
    assert stages == ["sessions", "metrics", "model", "render"]
    assert "SESSION session" in analyzed[0][0]


def test_background_generation_reports_result_finishes_and_closes(monkeypatch, tmp_path):
    monkeypatch.setattr(presentation, "TaskIndicator", Indicator)

    async def scenario():
        ui, shell = deps(tmp_path=tmp_path, lang="ru"), Shell()
        tasks = presentation.InsightsTasks()

        async def generate(*, on_progress):
            on_progress("model")
            return {"report_path": tmp_path / "report.html"}

        await presentation.insights_interactive(
            tasks=tasks,
            generate=generate,
            ui=ui,
            shell=shell,
        )
        task, = tasks._tasks
        await task
        await tasks.close()
        assert any("report.html" in str(item) for item in shell.out)
        assert "finish" in shell.out
        assert not tasks._tasks
        with pytest.raises(RuntimeError, match="closed"):
            await tasks.start(generate=generate, ui=ui, shell=shell)

    asyncio.run(scenario())


def test_controllers_have_independent_cancellation(monkeypatch, tmp_path):
    monkeypatch.setattr(presentation, "TaskIndicator", Indicator)

    async def scenario():
        one, two = presentation.InsightsTasks(), presentation.InsightsTasks()
        stopped = []
        started = [asyncio.Event(), asyncio.Event()]

        def generator(index):
            async def run(*, on_progress):
                started[index].set()
                try:
                    await asyncio.Future()
                finally:
                    stopped.append(index)

            return run

        await one.start(generate=generator(0), ui=deps(tmp_path=tmp_path), shell=Shell())
        await two.start(generate=generator(1), ui=deps(tmp_path=tmp_path), shell=Shell())
        await asyncio.gather(*[event.wait() for event in started])
        await one.close()
        assert stopped == [0]
        assert len(two._tasks) == 1
        await two.close()
        assert stopped == [0, 1]

    asyncio.run(scenario())


def test_generation_error_is_markup_escaped_and_indicator_finishes(monkeypatch, tmp_path):
    monkeypatch.setattr(presentation, "TaskIndicator", Indicator)

    async def scenario():
        shell = Shell()
        tasks = presentation.InsightsTasks()

        async def generate(*, on_progress):
            raise ValueError("[failed]")

        await tasks.start(generate=generate, ui=deps(tmp_path=tmp_path), shell=shell)
        task, = tasks._tasks
        await task
        await tasks.close()
        assert any(r"\[failed]" in str(item) for item in shell.out)
        assert "finish" in shell.out
        assert not tasks._tasks

    asyncio.run(scenario())
