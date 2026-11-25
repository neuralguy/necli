import asyncio
from types import SimpleNamespace

from necli.core.models.background import BackgroundJobSnapshot
from necli.interfaces.telegram.background_views import TelegramBackgroundViews
from necli.interfaces.telegram.subagent_views import TelegramSubagentViews, _SubsView


class Localization:
    def t(self, *, key, **kwargs):
        return key

    def format_duration(self, *, seconds, **kwargs):
        return str(seconds)


class Bridge:
    is_running = True
    is_silent_turn = False

    def __init__(self):
        self.sent = []
        self.edited = []

    async def send_immediate(self, *, text, reply_markup=None):
        self.sent.append((text, reply_markup))
        return len(self.sent)

    async def pin_message_by_id(self, *, message_id):
        return None

    async def edit_message_text_by_id(self, *, message_id, text, reply_markup=None):
        self.edited.append((message_id, text, reply_markup))

    async def unpin_message_by_id(self, *, message_id):
        return None

    def send(self, *, text):
        self.sent.append(text)

    def schedule_coro(self, *, coro):
        return asyncio.create_task(coro=coro)


class Diagnostics:
    def __init__(self):
        self.records = []

    def record(self, *, level, event_name, message, values):
        self.records.append((level, event_name, message, values))


class Tracker:
    name = "worker"
    running = False

    def _total_elapsed(self):
        """Return fixture elapsed time"""
        return 1

    def phase_names(self):
        return ["phase"]

    def phase_buffers(self, *, phase):
        return [
            SimpleNamespace(
                phase=phase,
                index=0,
                label="worker",
                status="done",
                elapsed=1,
                total_tokens=2,
                prompt="",
                error="",
                streaming_text="ok",
                response_history={},
                tool_events=[],
                revision=1,
            )
        ]


class Processes:
    def snapshot_job_output(self, *, job_id, max_chars):
        return "output"


async def _scenario_test_subagent_views_use_instance_localization_and_bridge():
    bridge = Bridge()
    views = TelegramSubagentViews(
        bridge=bridge, localization=Localization(), diagnostics=Diagnostics()
    )
    views.on_subagent_run(tracker=Tracker())
    await asyncio.sleep(0)
    assert bridge.sent
    assert "tgm.sub_pinned" in bridge.sent[0][0]
    views._view.message_id = 1
    views._view.last_text = ""
    await views.handle_callback(data="subv:np", callback_query=object())
    assert bridge.edited
    await views.close()


async def _scenario_test_background_views_render_snapshot_with_injected_dependencies():
    bridge = Bridge()
    views = TelegramBackgroundViews(
        bridge=bridge, localization=Localization(), processes=Processes(), diagnostics=Diagnostics()
    )
    snapshot = BackgroundJobSnapshot(
        id="job",
        command="run",
        cwd="/tmp",
        source_tool_call_id="call",
        status="running",
        output="output",
        exit_code=0,
        started_at=1,
        finished_at=None,
        delivered=False,
        revision=1,
        cancel_requested=False,
        deliver_result=False,
        visible=True,
        timeout=10,
    )
    rendered = views._render(snapshot=snapshot)
    assert "tgm.bg_started" in rendered
    assert "output" in rendered
    await views.close()


async def _scenario_test_background_observer_accepts_runtime_positional_callback():
    views = TelegramBackgroundViews(
        bridge=Bridge(),
        localization=Localization(),
        processes=Processes(),
        diagnostics=Diagnostics(),
    )
    snapshot = BackgroundJobSnapshot(
        id="job",
        command="run",
        cwd="/tmp",
        source_tool_call_id="call",
        status="running",
        output="output",
        exit_code=0,
        started_at=1,
        finished_at=None,
        delivered=False,
        revision=1,
        cancel_requested=False,
        deliver_result=False,
        visible=True,
        timeout=10,
    )
    views._on_event(snapshot, "started")
    await views.close()


async def _scenario_test_views_have_independent_state_and_close_owned_tasks():
    first = TelegramSubagentViews(
        bridge=Bridge(), localization=Localization(), diagnostics=Diagnostics()
    )
    second = TelegramSubagentViews(
        bridge=Bridge(), localization=Localization(), diagnostics=Diagnostics()
    )
    first._view = object()
    assert second._view is None
    task = asyncio.create_task(asyncio.sleep(10))
    first._tasks.add(task)
    await first.close()
    assert task.cancelled()
    await second.close()


def test_old_subagent_view_release_preserves_new_owner():
    views = TelegramSubagentViews(bridge=Bridge(), localization=Localization(), diagnostics=Diagnostics())
    old = _SubsView(owner=views, tracker=Tracker())
    new = _SubsView(owner=views, tracker=Tracker())
    views._view = new
    old._release()
    assert views._view is new
    new._release()
    assert views._view is None


# The Telegram view tests require no async test-runner plugin.


def test_subagent_views_use_instance_localization_and_bridge():
    """Run the async view scenario in a private event loop."""
    asyncio.run(_scenario_test_subagent_views_use_instance_localization_and_bridge())


def test_background_views_render_snapshot_with_injected_dependencies():
    """Run the async view scenario in a private event loop."""
    asyncio.run(_scenario_test_background_views_render_snapshot_with_injected_dependencies())


def test_background_observer_accepts_runtime_positional_callback():
    """Run the async view scenario in a private event loop."""
    asyncio.run(_scenario_test_background_observer_accepts_runtime_positional_callback())


def test_views_have_independent_state_and_close_owned_tasks():
    """Run the async view scenario in a private event loop."""
    asyncio.run(_scenario_test_views_have_independent_state_and_close_owned_tasks())
