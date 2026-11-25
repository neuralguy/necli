from unittest.mock import AsyncMock, MagicMock

import pytest

from necli.core.models.agent import ModelSelection
from necli.interfaces.cli.commands import turn_execution
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection


@pytest.mark.parametrize(("waiting", "expected_status"), [(True, "working"), (False, "done")])
async def test_file_references_reach_model_without_static_context_notice(monkeypatch, tmp_path, waiting, expected_status):
    """Keep referenced file content in the request without a separate static notice"""
    (tmp_path / "sample.txt").write_text(data="reference-content", encoding="utf-8")
    state = MagicMock()
    state.workdir = str(tmp_path)
    state.msg_num = 0
    state.mascot_hooks = None
    state.telegram_interactions = None
    state.pending_context = None
    state.mode_state = {"mode": "agent"}
    state.cur_model = "test"
    state.frontend_services.settings.get.return_value = False
    state.prompt_input.get_and_clear_images.return_value = []
    state.agent_run.model = ModelSelection(provider_id="test", model_id="test")
    state.agent_run.execute = AsyncMock()
    state.agent_run.context.has_running_subagents.return_value = False
    state.agent_run.context.waiting_for_background = waiting
    state.agent_run.runtime.background.has_pending_finished.return_value = False
    state.projection = CliAgentProjection()

    for name in ("_apply_pending_round_compress", "_maybe_auto_compress", "_evaluate_completed_mentor"):
        monkeypatch.setattr(target=turn_execution, name=name, value=AsyncMock())

    for name in ("_maybe_launch_recap", "build_status_line", "set_current_context", "set_session_terminal_title", "_set_activity_status", "_refresh_status", "create_run_presenter", "_notify_turn_done", "_print_response_separator", "_schedule_recap_output"):
        monkeypatch.setattr(target=turn_execution, name=name, value=MagicMock())

    async def execute(*, coroutine, **kwargs):
        """Await the submitted request without a terminal interrupt controller"""
        await coroutine
        return 0, False

    monkeypatch.setattr(target=turn_execution, name="_run_with_interrupt", value=execute)
    await turn_execution._run_turn(state=state, texts=["Explain @sample.txt"], tg_bridge=None)
    assert state.agent_run.execute.call_args.kwargs["request"].request.text == "--- @sample.txt ---\nreference-content\n--- end @sample.txt ---\n\nExplain @sample.txt"
    state.shell.print_static.assert_not_called()
    state.session.add_user_message.assert_called_once_with(content="Explain @sample.txt", model="test", attachments=[])
    turn_execution._set_activity_status.assert_called_with(state=state, status=expected_status)
