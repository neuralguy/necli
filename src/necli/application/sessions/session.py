import time
import uuid
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime

from necli.application.sessions.accounting import UsageAccounting
from necli.application.sessions.transcript import serialize_tool_result
from necli.core.models.archive import ArchivedMapping
from necli.core.models.session import CompressionBoundary as CompressionRecord
from necli.core.models.session import Message
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.models.usage import accumulate_usage
from necli.core.ports.pricing import PricingCatalog
from necli.core.ports.tokens import TokenCounter


def _validate_session_id(session_id: str) -> str:
    """Validate and normalize a persisted session identifier"""
    value = session_id.strip()

    if (
        not value
        or value in {".", ".."}
        or "\x00" in value
        or "/" in value
        or "\\" in value
        or "\n" in value
        or "\r" in value
    ):
        raise ValueError(f"Invalid session id: {session_id!r}")

    return value


def _usage_rows(messages: list[Message]) -> list[tuple]:
    """Convert messages into normalized accounting rows"""
    rows = []

    for message in messages:
        if isinstance(message.usage, dict):
            usage = message.usage
        else:
            usage = None

        rows.append(
            (
                message.id,
                message.timestamp,
                "runtime_event" if message.role == "user" and _is_runtime_history_message(message) else message.role,
                message.tokens,
                message.model,
                usage,
            )
        )

    return rows


def iter_assistant_usage(*, rows, token_counter: TokenCounter, compressions=(), base_round_count: int = 0):
    """Yield compression-aware model usage for each assistant row

    Exact provider usage wins when available. Otherwise input tokens are estimated
    from the raw messages active for that user round plus the latest compression
    summary created before that round.
    """
    indexes: dict[str, int] = {}
    prefix_tokens = [0]
    round_numbers = []
    round_number = int(base_round_count)

    for index, row in enumerate(rows):
        message_id, _timestamp, role, tokens, _model, _usage = row

        if message_id:
            lookup_id = str(message_id)
        else:
            lookup_id = f"__row_{index}"

        if lookup_id in indexes:
            raise ValueError(f"duplicate message id in accounting rows: {message_id!r}")

        indexes[lookup_id] = index

        if role == "user":
            round_number += 1

        round_numbers.append(round_number)

        if role in ("user", "system", "tool_result", "assistant", "runtime_event"):
            context_tokens = tokens
        else:
            context_tokens = 0

        prefix_tokens.append(prefix_tokens[-1] + context_tokens)

    normalized_compressions = []
    previous_boundary = -1
    previous_round_count = int(base_round_count)

    for compression_round_count, through_message_id, summary in compressions:
        boundary = indexes.get(through_message_id)

        if boundary is None:
            raise ValueError(
                f"compression accounting boundary references missing message: {through_message_id!r}"
            )

        normalized_round_count = int(compression_round_count)

        if boundary < previous_boundary:
            raise ValueError("compression accounting boundaries must not move backwards")

        if normalized_round_count < previous_round_count:
            raise ValueError("compression accounting round counts must not move backwards")

        if normalized_round_count < round_numbers[boundary]:
            raise ValueError("compression accounting round count is before its boundary")

        if normalized_round_count > round_number:
            raise ValueError("compression accounting round count exceeds history")

        normalized_compressions.append(
            (normalized_round_count, boundary, str(summary))
        )
        previous_boundary = boundary
        previous_round_count = normalized_round_count

    for index, row in enumerate(rows):
        _message_id, _timestamp, role, tokens, model, usage = row

        if role != "assistant":
            continue

        if usage and (usage.get("input") or usage.get("output")):
            all_input = int(usage.get("input") or 0)
            output_tokens = int(usage.get("output") or 0) or tokens
        else:
            start = 0
            summary_tokens = 0
            assistant_round = round_numbers[index]

            for compression_round_count, boundary, summary in normalized_compressions:
                if compression_round_count < assistant_round:
                    start = boundary + 1
                    summary_tokens = token_counter.count(text=summary, model=model)

            all_input = prefix_tokens[index] - prefix_tokens[start] + summary_tokens
            output_tokens = tokens

        yield model, all_input, output_tokens, usage


def _is_runtime_history_message(message: Message) -> bool:
    """Exclude synthetic NeCLI user events from user-round accounting."""
    return bool(getattr(message, "synthetic", False))


class Session:
    """Store one conversation and provide message, compression, and accounting operations"""

    def __init__(
        self,
        session_id: str | None = None,
        title: str | None = None,
        working_dir: str | None = None,
        *,
        pricing: PricingCatalog,
        token_counter: TokenCounter,
    ):
        """Initialize a new or restored conversation session"""

        if session_id:
            self.id = _validate_session_id(session_id=session_id)
        else:
            self.id = self._generate_id()

        self.title = title or ""
        self.working_dir = working_dir or ""
        self.created_at = time.time()
        self.updated_at = time.time()
        self.messages: list[Message] = []
        self.compressions: list[CompressionRecord] = []
        self.compression_error: str | None = None
        self._cost_cache: dict | None = None
        self._compressed_stats: dict | None = None
        self.system_prompt_tokens: int = 0
        self.last_provider_input: int = 0
        self._last_assistant_tokens: int = 0
        self.subagent_input_tokens: int = 0
        self.subagent_output_tokens: int = 0
        self.subagent_cache_read_tokens: int = 0
        self.task_runs: list[dict] = []
        self.archive_payload: Callable[..., object] | None = None
        self.subagent_runs: list[dict] = []
        self.pending_subagent_runs: dict[str, dict] = {}
        self.subagent_activity: list[dict] = []
        self.subagent_usage: dict[str, dict[str, int]] = {}
        self.accounting = UsageAccounting(pricing=pricing)
        self.token_counter = token_counter
        self.on_message: Callable[..., None] | None = None
        self.journal_position = 0
        self.notes_dirty = False

    def copy_history_from(self, source: "Session") -> None:
        """Copy archived dialogue, compression state, and accounting from another session"""
        self.messages = deepcopy(x=source.messages)
        self.compressions = [
            CompressionRecord.from_dict(data=compression.to_dict())
            for compression in source.compressions
        ]
        if source._compressed_stats:
            self._compressed_stats = dict(source._compressed_stats)
        else:
            self._compressed_stats = None
        self.system_prompt_tokens = source.system_prompt_tokens
        self.last_provider_input = source.last_provider_input
        self._last_assistant_tokens = source._last_assistant_tokens
        self.subagent_input_tokens = source.subagent_input_tokens
        self.subagent_output_tokens = source.subagent_output_tokens
        self.subagent_cache_read_tokens = int(
            getattr(source, "subagent_cache_read_tokens", 0) or 0
        )
        self.subagent_runs = deepcopy(x=source.subagent_runs)
        self.subagent_activity = deepcopy(x=source.subagent_activity)
        self.task_runs = deepcopy(x=source.task_runs)
        self.subagent_usage = {
            model: dict(tokens) for model, tokens in source.subagent_usage.items()
        }
        self.title = source.title
        self._cost_cache = None

    @staticmethod
    def _generate_id() -> str:
        """Generate a time-based identifier with a random suffix"""
        now = datetime.now()
        date_part = now.strftime("%Y%m%d_%H%M%S")
        uid_part = uuid.uuid4().hex[:6]
        return f"{date_part}_{uid_part}"

    def _last_message_id(self) -> str:
        """Return the identifier of the latest message when present"""

        if self.messages:
            return self.messages[-1].id

        return ""

    def _next_message_id(self) -> str:
        """Return the next sequential archive message identifier"""
        next_number = len(self.messages) + 1
        return str(next_number)

    def add_user_message(
        self, content: str, model: str = "", attachments: list | None = None
    ) -> Message:
        """Append a user message and initialize session metadata"""
        msg = Message(
            role="user",
            content=content,
            model=model,
            id=self._next_message_id(),
            parent_id=self._last_message_id(),
            attachments=attachments,
            tokens=self.token_counter.count(text=content, model=model),
        )
        self.messages.append(msg)
        self._cost_cache = None
        self.updated_at = time.time()
        self._auto_title(user_text=content)

        if self.on_message is not None:
            self.on_message(session=self, message=msg)

        return msg

    def add_assistant_message(
        self,
        content: str,
        model: str = "",
        duration: float = 0.0,
        usage: dict | None = None,
        reasoning: str = "",
    ) -> Message:
        """Append an assistant message and reconcile provider usage"""
        msg = Message(
            role="assistant",
            content=content,
            model=model,
            duration=duration,
            usage=usage,
            id=self._next_message_id(),
            parent_id=self._last_message_id(),
            reasoning=reasoning,
            tokens=int((usage or {}).get("output") or 0) or self.token_counter.count(text=content, model=model),
        )

        token_updates = {}

        if usage:
            inp = int(usage.get("input") or 0)

            if inp > 0:
                self.last_provider_input = inp

            token_updates = self._reconcile_input_tokens(real_input=inp, model=model)

        self._last_assistant_tokens = msg.tokens
        self.messages.append(msg)
        self._cost_cache = None
        self.updated_at = time.time()

        if self.on_message is not None:
            self.on_message(session=self, message=msg, token_updates=token_updates)

        return msg

    def _reconcile_input_tokens(self, real_input: int, model: str) -> dict[str, int]:
        """Distribute measured provider input across estimated active input messages

        Assistant output, the current compression summary, and system-prompt tokens
        remain separate because provider input already includes them. Archived messages
        before the latest compression boundary must never be rescaled by a later request.
        """

        if real_input <= 0 or not self.messages:
            return {}

        active_messages = self.active_messages
        assistant_tokens = sum(m.tokens for m in active_messages if m.role == "assistant")
        compression_tokens = 0
        compression = self.latest_compression

        if compression is not None:
            compression_tokens = self.token_counter.count(text=compression.summary, model=model)
        target_non_assistant = (
            real_input - assistant_tokens - compression_tokens - self.system_prompt_tokens
        )
        heuristic_sum = sum(m.tokens for m in active_messages if m.role != "assistant")

        if target_non_assistant <= 0 or heuristic_sum <= 0:
            return {}

        ratio = target_non_assistant / heuristic_sum

        if abs(ratio - 1.0) < 0.02:
            return {}

        updates = {}

        for message in active_messages:
            if message.role != "assistant" and message.tokens > 0:
                tokens = max(1, round(message.tokens * ratio))

                if tokens != message.tokens:
                    message.tokens = tokens
                    updates[message.id] = tokens

        return updates

    def add_system_message(self, content: str, model: str = "") -> Message:
        """Append a system message"""
        msg = Message(
            role="system",
            content=content,
            tokens=self.token_counter.count(text=content, model=model),
            model=model,
            id=self._next_message_id(),
        )
        self.messages.append(msg)
        self._cost_cache = None
        self.updated_at = time.time()

        if self.on_message is not None:
            self.on_message(session=self, message=msg)

        return msg

    def add_runtime_event(self, *, content: str, model: str = "") -> Message:
        """Persist a synthetic user-role runtime event without treating it as a user prompt."""
        from necli.application.prompts.runtime_events import is_runtime_event
        if not is_runtime_event(content):
            raise ValueError("Runtime events must use the NeCLI event envelope")
        msg = Message(
            role="user",
            synthetic=True,
            content=content,
            model=model,
            id=self._next_message_id(),
            parent_id=self._last_message_id(),
            tokens=self.token_counter.count(text=content, model=model),
        )
        self.messages.append(msg)
        self._cost_cache = None
        self.updated_at = time.time()
        if self.on_message is not None:
            self.on_message(session=self, message=msg)
        return msg

    def add_tool_result(
        self,
        content: str,
        model: str = "",
        tool_results: list[dict] | None = None,
    ) -> Message:
        """Append tool output and structured replay metadata linked to the preceding message"""
        msg = Message(
            role="tool_result",
            content=content,
            model=model,
            id=self._next_message_id(),
            parent_id=self._last_message_id(),
            tool_results=tool_results,
            tokens=self.token_counter.count(text=content, model=model),
        )
        self.messages.append(msg)
        self._cost_cache = None
        self.updated_at = time.time()

        if self.on_message is not None:
            self.on_message(session=self, message=msg)

        return msg

    def add_background_result(self, *, call: ToolCall, result: ToolResult) -> Message:
        """Append a background completion for replay without adding model-context tokens"""
        message = Message(
            role="background_result",
            content=result.output,
            id=self._next_message_id(),
            tool_calls=[{"id": call.id, "name": call.tool_name, "args": call.args}],
            tool_results=[serialize_tool_result(result=result)],
            tokens=0,
        )
        self.messages.append(message)
        self.updated_at = message.timestamp

        if self.on_message is not None:
            self.on_message(session=self, message=message)

        return message

    def add_worked_message(self, content: str, model: str = "") -> Message:
        """Append replay metadata for a completed working round"""
        msg = Message(
            role="worked",
            content=content,
            tokens=self.token_counter.count(text=content, model=model),
            model=model,
            id=self._next_message_id(),
        )
        self.messages.append(msg)
        self.updated_at = time.time()

        if self.on_message is not None:
            self.on_message(session=self, message=msg)

        return msg

    def add_tool_call_message(self, content: str = "", model: str = "", *, tool_calls: list[dict] | None = None) -> Message:
        """Append native tool-call metadata for replay and restoration"""
        msg = Message(
            role="tool_call",
            content=content,
            tool_calls=tool_calls,
            tokens=self.token_counter.count(text=content, model=model),
            model=model,
            id=self._next_message_id(),
        )
        self.messages.append(msg)
        self.updated_at = time.time()

        if self.on_message is not None:
            self.on_message(session=self, message=msg)

        return msg

    def _message_index(self, message_id: str) -> int:
        """Return the unique index of a persisted message identifier"""
        matches = [index for index, message in enumerate(self.messages) if message.id == message_id]

        if len(matches) != 1:
            raise ValueError(f"compression boundary references invalid message id: {message_id!r}")

        return matches[0]

    def validate_compressions(self) -> None:
        """Validate compression identifiers, boundaries, and saved round counts"""
        seen_ids: set[str] = set()
        previous_boundary = -1
        legacy_rounds = int((self._compressed_stats or {}).get("messages") or 0)
        previous_round_count = legacy_rounds
        total_round_count = self.message_count

        for compression in self.compressions:
            if compression.id in seen_ids:
                raise ValueError(f"duplicate compression id: {compression.id!r}")

            seen_ids.add(compression.id)
            boundary = self._message_index(message_id=compression.through_message_id)

            if boundary < previous_boundary:
                raise ValueError("compression boundaries must not move backwards")

            covered_rounds = legacy_rounds + sum(
                1 for message in self.messages[: boundary + 1]
                if message.role == "user" and not _is_runtime_history_message(message)
            )

            if compression.round_count < covered_rounds:
                raise ValueError("compression round_count is before its message boundary")

            if compression.round_count > total_round_count:
                raise ValueError("compression round_count exceeds the session history")

            if compression.round_count < previous_round_count:
                raise ValueError("compression round counts must not move backwards")

            previous_boundary = boundary
            previous_round_count = compression.round_count

    @property
    def latest_compression(self) -> CompressionRecord | None:
        """Return the most recent compression record when present"""

        if self.compressions:
            return self.compressions[-1]

        return None

    @property
    def active_start_index(self) -> int:
        """Return the first raw message after the latest compression boundary"""
        compression = self.latest_compression

        if compression is None:
            return 0

        return self._message_index(message_id=compression.through_message_id) + 1

    @property
    def active_messages(self) -> list[Message]:
        """Return raw messages currently visible to the provider after compression"""
        return self.messages[self.active_start_index :]

    @property
    def active_compression_tokens(self) -> int:
        """Estimate latest summary tokens with the session's most recent model"""
        compression = self.latest_compression

        if compression is None:
            return 0

        return self.token_counter.count(text=compression.summary, model=self.last_model)

    @property
    def legacy_compression_summary(self) -> str:
        """Return the surviving summary from a destructively compressed legacy history"""

        if self.compressions or not self._compressed_stats or len(self.messages) < 2:
            return ""

        meta, summary = self.messages[:2]

        if (
            meta.role == "system"
            and meta.content.lstrip().startswith("[compressed")
            and summary.role == "system"
        ):
            return summary.content

        return ""

    def _round_boundaries(self) -> list[int]:
        """Return active message indexes where user rounds begin"""
        start = self.active_start_index
        return [
            index
            for index, message in enumerate(self.messages)
            if index >= start and message.role == "user"
            and not _is_runtime_history_message(message)
        ]

    def tail_split_index(self, keep_recent_rounds: int) -> int:
        """Find the start of the requested number of recent active user rounds"""
        bounds = self._round_boundaries()

        if len(bounds) <= keep_recent_rounds:
            return 0

        return bounds[len(bounds) - keep_recent_rounds]

    def _auto_title(self, user_text: str) -> None:
        """Derive a title from the first user message"""

        if not self.title:
            self.title = " ".join(user_text.strip().split())

    @property
    def models_used(self) -> list[str]:
        """Return distinct known models in first-use order"""
        seen = set()
        result = []

        for m in self.messages:
            if m.model and m.model not in seen and m.model != "unknown":
                seen.add(m.model)
                result.append(m.model)

        return result

    @property
    def last_model(self) -> str:
        """Return the most recently used known model"""

        for m in reversed(self.messages):
            if m.model and m.model != "unknown":
                return m.model

        return ""

    @property
    def cache_read_tokens(self) -> int:
        """Return cache-read tokens across legacy aggregates and full history"""

        if self._compressed_stats:
            base = self._compressed_stats.get("cache_read_tokens", 0)
        else:
            base = 0

        current = sum(
            int((m.usage or {}).get("cache_read") or 0)
            for m in self.messages
            if m.role == "assistant" and isinstance(m.usage, dict)
        )
        return base + current

    @property
    def input_tokens(self) -> int:
        """Return billed input tokens across legacy aggregates and full history"""

        if self._compressed_stats:
            base = self._compressed_stats.get("input_tokens", 0)
        else:
            base = 0

        return base + sum(s["input_tokens"] for s in self._compute_cost().values())

    @property
    def output_tokens(self) -> int:
        """Return assistant output tokens across legacy aggregates and full history"""

        if self._compressed_stats:
            base = self._compressed_stats.get("output_tokens", 0)
        else:
            base = 0

        return base + sum(m.tokens for m in self.messages if m.role == "assistant")

    @property
    def total_tokens(self) -> int:
        """Return total billed main-agent input and output tokens"""
        return self.input_tokens + self.output_tokens

    def _subagent_worker(self, *, run_id: str, index: int) -> dict:
        """Find or create the writable timeline for one worker"""
        for position, worker in enumerate(self.subagent_activity):
            if worker["run_id"] == run_id and worker["index"] == index:
                if isinstance(worker, ArchivedMapping):
                    worker = worker.materialize()
                    self.subagent_activity[position] = worker

                return worker

        worker = {
            "run_id": run_id,
            "index": index,
            "model": "",
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "calls": [],
        }
        self.subagent_activity.append(worker)
        return worker

    def apply_subagent_progress(self, *, event: dict) -> None:
        """Apply one worker event to the export timeline without adding messages"""
        worker = self._subagent_worker(run_id=event["run_id"], index=event["index"])

        if event["model"]:
            worker["model"] = event["model"]

        if event["kind"] == "subagent_usage":
            for field, value in event["usage"].items():
                worker[field] = worker.get(field, 0) + value

            worker["usage_sequence"] = event["iteration"]
            worker.setdefault("usage_samples", []).append((event["timestamp"], event["model"], event["usage"]))
            self.add_subagent_usage(model=event["model"], **event["usage"])
        elif event["kind"] == "subagent_tool_started":
            worker["calls"].append(event["call"].copy())
        else:
            call = worker["calls"][event["call_index"]]
            call.update(finished_at=event["finished_at"], completion_order=event["completion_order"], result=event["result"])
            worker["completed_calls"] = worker.get("completed_calls", 0) + 1

    def apply_subagent_archive(self, *, task: ArchivedMapping, terminal: dict | None) -> None:
        """Merge a durable completion without changing dialogue or worker accounting"""
        run_id = task["id"]

        if not any(run["id"] == run_id for run in self.task_runs):
            self.task_runs.append(task)

        if terminal is not None and not any(run.get("run_id") == run_id for run in self.subagent_runs):
            self.subagent_runs.append(terminal)

        for worker in self.subagent_activity:
            if worker["run_id"] == run_id:
                worker["finished"] = True

    def add_subagent_run(self, run: dict) -> None:
        """Append one completed subagent run to the session archive"""
        self.subagent_runs.append(run)
        self.updated_at = time.time()

    def add_subagent_usage(
        self,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
        model: str = "",
    ) -> None:
        """Add billed subagent tokens to session totals and per-model accounting"""
        self.subagent_input_tokens += input_tokens
        self.subagent_output_tokens += output_tokens
        self.subagent_cache_read_tokens += cache_read_tokens

        if not model:
            return

        accumulate_usage(usage=self.subagent_usage, model=model, input_tokens=input_tokens, output_tokens=output_tokens, cache_read_tokens=cache_read_tokens)

    @property
    def context_tokens(self) -> int:
        """Return the best available estimate of the next active provider context"""

        if self.last_provider_input > 0:
            return self.last_provider_input + self._last_assistant_tokens

        active = self.active_messages
        active_tokens = sum(
            message.tokens
            for message in active
            if message.role in ("user", "system", "tool_result", "assistant")
        )
        return active_tokens + self.active_compression_tokens + self.system_prompt_tokens

    def assistant_usage(self):
        """Yield compression-aware accounting data for each assistant message"""

        rows = _usage_rows(messages=self.messages)
        compressions = [
            (compression.round_count, compression.through_message_id, compression.summary)
            for compression in self.compressions
        ]
        legacy_rounds = int((self._compressed_stats or {}).get("messages") or 0)
        return iter_assistant_usage(
            rows=rows,
            token_counter=self.token_counter,
            compressions=compressions,
            base_round_count=legacy_rounds,
        )

    def _compute_cost(self) -> dict:
        """Calculate and cache current message costs grouped by model"""

        if self._cost_cache is not None:
            return self._cost_cache

        self._cost_cache = self.accounting.compute(usages=self.assistant_usage())
        return self._cost_cache

    @property
    def subagent_cost(self) -> float:
        """Return the billed cost of per-model subagent usage"""
        return self.accounting.subagent_cost(usage=self.subagent_usage)

    @property
    def total_cost(self) -> float:
        """Return cost across legacy aggregates and full history"""

        if self._compressed_stats:
            base = self._compressed_stats.get("total_cost", 0.0)
        else:
            base = 0.0

        return (
            base
            + sum(s["total_cost"] for s in self._compute_cost().values())
            + self.subagent_cost
        )

    @property
    def total_duration(self) -> float:
        """Return total assistant response duration in current history"""
        return sum(m.duration for m in self.messages if m.role == "assistant" and m.duration)

    @property
    def compression_round_count(self) -> int:
        """Return the exact user-round count saved by the latest compression"""
        compression = self.latest_compression

        if compression is not None:
            return compression.round_count

        return int((self._compressed_stats or {}).get("messages") or 0)

    @property
    def message_count(self) -> int:
        """Return user-round count across recoverable legacy and full current history"""

        if self._compressed_stats:
            base = self._compressed_stats["messages"]
        else:
            base = 0

        return base + sum(1 for m in self.messages if m.role == "user" and not _is_runtime_history_message(m))

    def summary(self) -> dict:
        """Build serializable session metadata and accounting totals"""
        cost_data = self._compute_cost()
        total_cost = self.total_cost
        cost_by_model = {}

        for model, values in cost_data.items():
            if model in ("unknown", ""):
                continue

            rounded_values = {}

            for key, value in values.items():
                if isinstance(value, float):
                    rounded_values[key] = round(value, 8)
                else:
                    rounded_values[key] = value

            cost_by_model[model] = rounded_values

        return {
            "id": self.id,
            "title": self.title,
            "working_dir": self.working_dir,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "models": self.models_used,
            "last_model": self.last_model,
            "messages": self.message_count,
            "cache_read_tokens": self.cache_read_tokens,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "subagent_input_tokens": self.subagent_input_tokens,
            "subagent_output_tokens": self.subagent_output_tokens,
            "subagent_cache_read_tokens": self.subagent_cache_read_tokens,
            "subagent_usage": self.subagent_usage,
            "total_tokens": self.total_tokens,
            "context_tokens": self.context_tokens,
            "total_cost": round(total_cost, 8),
            "total_duration": round(self.total_duration, 2),
            "cost_by_model": cost_by_model,
            "compressed_stats": self._compressed_stats,
        }
