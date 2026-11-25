from __future__ import annotations

import json
from functools import partial
from pathlib import Path

import pytest

from necli.application.sessions.compression import CompressionService
from necli.application.sessions.session import Session as SessionAggregate
from necli.bootstrap.session import create_session_service
from necli.core.models.session import CompressionBoundary as CompressionRecord
from necli.core.models.session import Message
from necli.infrastructure.providers.pricing import ModelPricingCatalog
from necli.infrastructure.session.token_counter import LocalTokenCounter
from necli.infrastructure.session.tokens import count_tokens

Session = partial(
    SessionAggregate, pricing=ModelPricingCatalog(), token_counter=LocalTokenCounter()
)


@pytest.fixture(autouse=True)
def redirect_sessions_dir(tmp_path: Path):
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    yield sessions_dir


def test_session_dir_resolves_under_sessions_dir(redirect_sessions_dir: Path) -> None:
    session = Session(session_id="session_dir_probe", working_dir="/tmp")

    assert (
        create_session_service(
            root=redirect_sessions_dir,
            pricing=ModelPricingCatalog(),
            token_counter=LocalTokenCounter(),
        ).location(session=session)
        == redirect_sessions_dir / "session_dir_probe"
    )


def test_add_user_message_initializes_title_and_rounds(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")

    session.add_user_message(content="What does this project do?", model="")

    assert session.title == "What does this project do?"
    assert session.message_count == 1


@pytest.mark.parametrize("model", ["glm-5.3", "claude-opus"])
@pytest.mark.parametrize("padding", [0, 8_000])
def test_session_records_special_markers_in_messages(model: str, padding: int) -> None:
    """Preserve literal special markers across message accounting paths"""
    session = Session(working_dir="/tmp")
    content = "Source contains <|endoftext|> and <|endofprompt|>" + "a" * padding

    session.add_user_message(content=content, model=model)
    session.add_tool_result(content=content, model=model)
    session.add_assistant_message(content=content, model=model)

    assert [message.role for message in session.messages] == ["user", "tool_result", "assistant"]
    assert [message.content for message in session.messages] == [content, content, content]
    assert all(message.tokens > 0 for message in session.messages)
    assert session.input_tokens > 0
    assert session.output_tokens > 0


def test_add_user_message_explicit_title_preserved(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp", title="Custom title")

    session.add_user_message(content="First user question here", model="")

    assert session.title == "Custom title"


def test_add_assistant_message_records_provider_usage(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Short question", model="")

    session.add_assistant_message(
        content="Answer",
        model="gpt-5.6-sol",
        usage={"input": 50_000, "output": 30},
    )

    assert session.input_tokens == 50_000
    assert session.last_provider_input == 50_000


def test_add_assistant_message_estimates_without_usage(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(
        content="A reasonably long user question that consumes tokens", model=""
    )

    session.add_assistant_message(content="Answer without usage", model="gpt-5.6-sol")

    assert session.input_tokens > 0
    assert session.output_tokens > 0


def test_output_tokens_count_assistant_rows(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")
    session.add_assistant_message(
        content="One", model="probe-model", usage={"input": 10, "output": 5}
    )
    session.add_user_message(content="Second", model="")
    session.add_assistant_message(
        content="Two", model="probe-model", usage={"input": 20, "output": 7}
    )

    assert session.output_tokens == 12


def test_total_tokens_sums_input_and_output(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")
    session.add_assistant_message(
        content="Answer", model="probe-model", usage={"input": 100, "output": 40}
    )

    assert session.total_tokens == session.input_tokens + session.output_tokens


def test_cache_read_tokens_accumulate(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")

    session.add_assistant_message(
        content="One", model="probe-model", usage={"input": 10, "output": 5, "cache_read": 30}
    )
    session.add_assistant_message(
        content="Two", model="probe-model", usage={"input": 20, "output": 6, "cache_read": 12}
    )

    assert session.cache_read_tokens == 42


def test_cost_uses_model_catalog_pricing(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")

    session.add_assistant_message(
        content="Answer", model="gpt-5.6-sol", usage={"input": 1_000_000, "output": 1_000_000}
    )

    assert session.total_cost == pytest.approx(24.0)


def test_add_tool_result_and_tool_call_message_round_trip(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")

    session.add_tool_call_message(
        content=json.dumps([{"name": "shell", "args": {"command": "ls"}}]), model=""
    )
    session.add_tool_result(
        content="$ ls\nfile\n[exit 0]",
        tool_results=[
            {"name": "shell", "status": "ok", "output": "file", "exit_code": 0, "command": "ls"}
        ],
    )

    roles = [message.role for message in session.messages]
    assert roles == ["tool_call", "tool_result"]
    assert session.messages[1].tool_results[0]["name"] == "shell"


def test_compress_reset_records_full_boundary(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")
    session.add_assistant_message(content="Answer", model="probe-model")

    CompressionService(session=session).compress_reset(
        compressed_text="Summary of the round", model="probe-model"
    )

    assert session.latest_compression.compression_type == "full"
    assert session.compression_round_count == 1
    assert session.active_messages == []


def test_compress_reset_partial_preserves_archive(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    for index in range(3):
        session.add_user_message(content=f"Question {index}", model="")
        session.add_assistant_message(content=f"Answer {index}", model="probe-model")

    compressed = CompressionService(session=session).compress_reset_partial(
        compressed_text="Summary of early rounds",
        tail_index=4,
        model="probe-model",
    )

    assert compressed == 2
    assert session.latest_compression.compression_type == "partial"
    assert len(session.messages) == 6
    assert [message.role for message in session.active_messages] == ["user", "assistant"]


def test_compress_reset_rejects_duplicate_boundary(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")
    session.add_assistant_message(content="Answer", model="probe-model")
    CompressionService(session=session).compress_reset(
        compressed_text="Summary", model="probe-model"
    )

    with pytest.raises(ValueError):
        CompressionService(session=session).compress_reset(
            compressed_text="Summary again", model="probe-model"
        )


def test_compress_reset_rejects_empty_session(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")

    with pytest.raises(ValueError):
        CompressionService(session=session).compress_reset(
            compressed_text="Summary", model="probe-model"
        )


def test_compress_reset_partial_rejects_assistant_tail(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")
    session.add_assistant_message(content="Answer", model="probe-model")

    with pytest.raises(ValueError):
        CompressionService(session=session).compress_reset_partial(
            compressed_text="Summary", tail_index=1, model="probe-model"
        )


def test_validate_compressions_rejects_missing_boundary(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")
    session.compressions.append(
        CompressionRecord(
            summary="Summary",
            through_message_id="missing-id",
            compression_type="full",
            round_count=1,
        )
    )

    with pytest.raises(ValueError):
        session.validate_compressions()


def test_active_messages_after_compression(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question one", model="")
    session.add_assistant_message(content="Answer one", model="probe-model")
    CompressionService(session=session).compress_reset(
        compressed_text="Summary", model="probe-model"
    )

    assert session.active_start_index == 2
    assert [message.role for message in session.active_messages] == []


def test_build_compress_text_includes_summary(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question one", model="")
    session.add_assistant_message(content="Answer one", model="probe-model")
    CompressionService(session=session).compress_reset(
        compressed_text="Early summary", model="probe-model"
    )
    session.add_user_message(content="Question two", model="")
    session.add_assistant_message(content="Answer two", model="probe-model")

    text = CompressionService(session=session).build_compress_text()

    assert "Early summary" in text
    assert "Question two" in text


def test_build_compress_text_excludes_compressed_rounds(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question one", model="")
    session.add_assistant_message(content="Answer one", model="probe-model")
    CompressionService(session=session).compress_reset(
        compressed_text="Summary", model="probe-model"
    )
    session.add_user_message(content="Question two", model="")
    session.add_assistant_message(content="Answer two", model="probe-model")

    text = CompressionService(session=session).build_compress_text()

    assert "Question one" not in text


def test_build_compress_text_truncates_large_transcript(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="x" * 200_000, model="")

    text = CompressionService(session=session).build_compress_text()

    assert len(text) < 200_000


def test_tail_split_index_finds_recent_rounds(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    for index in range(4):
        session.add_user_message(content=f"Question {index}", model="")
        session.add_assistant_message(content=f"Answer {index}", model="probe-model")

    assert session.tail_split_index(keep_recent_rounds=2) == 4


def test_estimated_input_includes_compression_summary(redirect_sessions_dir: Path) -> None:
    summary_text = "Summary text of the first round that is fairly long and adds tokens"
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question one", model="")
    session.add_assistant_message(content="Answer one", model="gpt-5.6-sol")
    CompressionService(session=session).compress_reset(
        compressed_text=summary_text, model="gpt-5.6-sol"
    )
    session.add_user_message(content="Question two", model="")
    session.add_assistant_message(content="Answer two without usage", model="gpt-5.6-sol")

    summary_tokens = count_tokens(text=summary_text, model="gpt-5.6-sol")
    last_answer = session.messages[-1]
    last_question = session.messages[-2]
    first_answer = session.messages[1]

    assert last_answer.tokens == count_tokens(text=last_answer.content, model="gpt-5.6-sol")
    assert session.input_tokens == first_answer.tokens + last_question.tokens + summary_tokens


def test_context_tokens_uses_provider_input(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")
    session.add_assistant_message(
        content="Answer", model="probe-model", usage={"input": 5_000, "output": 30}
    )

    assert session.context_tokens == 5_030


def test_message_count_counts_user_rounds(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    for index in range(3):
        session.add_user_message(content=f"Question {index}", model="")
        session.add_assistant_message(content=f"Answer {index}", model="probe-model")

    assert session.message_count == 3


def test_models_used_and_last_model(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")
    session.add_user_message(content="Question", model="")
    session.add_assistant_message(content="One", model="model-a", usage={"input": 10, "output": 5})
    session.add_assistant_message(content="Two", model="model-b", usage={"input": 20, "output": 5})
    session.add_assistant_message(
        content="Three", model="model-a", usage={"input": 30, "output": 5}
    )

    assert session.models_used == ["model-a", "model-b"]
    assert session.last_model == "model-a"


def test_subagent_usage_accumulates_per_model(redirect_sessions_dir: Path) -> None:
    session = Session(working_dir="/tmp")

    session.add_subagent_usage(
        input_tokens=100, output_tokens=50, cache_read_tokens=10, model="sub-model"
    )
    session.add_subagent_usage(
        input_tokens=20, output_tokens=10, cache_read_tokens=0, model="sub-model"
    )

    assert session.subagent_input_tokens == 120
    assert session.subagent_output_tokens == 60
    assert session.subagent_cache_read_tokens == 10
    assert session.subagent_usage["sub-model"]["input_tokens"] == 120


def test_compression_record_round_trip() -> None:
    record = CompressionRecord(
        summary="Summary",
        through_message_id="m1",
        compression_type="full",
        round_count=1,
        model="probe-model",
        timestamp=1_600_000_000.0,
        id="abc123",
    )

    restored = CompressionRecord.from_dict(data=record.to_dict())

    assert restored.id == "abc123"
    assert restored.compression_type == "full"
    assert restored.round_count == 1
    assert restored.through_message_id == "m1"


def test_compression_record_rejects_invalid_type() -> None:
    with pytest.raises(ValueError):
        CompressionRecord(
            summary="Summary",
            through_message_id="m1",
            compression_type="invalid",
            round_count=1,
        )


def test_message_round_trip_preserves_metadata() -> None:
    message = Message(
        role="assistant",
        content="Hello",
        model="probe-model",
        timestamp=1_600_000_000.0,
        tokens=5,
        duration=1.5,
        usage={"input": 10, "output": 5},
        id="abc123",
        reasoning="thought",
        tool_results=[{"name": "shell", "status": "ok"}],
    )

    restored = Message.from_dict(d=message.to_dict())

    assert restored.id == "abc123"
    assert restored.model == "probe-model"
    assert restored.tokens == 5
    assert restored.usage == {"input": 10, "output": 5}
    assert restored.reasoning == "thought"
    assert restored.tool_results == [{"name": "shell", "status": "ok"}]
