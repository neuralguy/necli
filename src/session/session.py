"""Manage conversation history, token accounting, cost calculation, and compression state

Classes:
    Session: Stores one conversation and provides message, compression, and accounting operations
        __init__: Initializes a new or restored conversation session
        copy_history_from: Copies archived dialogue and compression state from another session
        ensure_dir: Creates the session directory when persistence needs it
        _generate_id: Generates a time-based identifier with a random suffix
        _make_slug: Converts user text into a bounded filesystem-safe slug
        _rename_for_first_message: Renames a new session from its technical identifier
        _last_message_id: Returns the identifier of the latest message when present
        _next_message_id: Returns the next sequential archive message identifier
        add_user_message: Appends a user message and initializes session metadata
        add_assistant_message: Appends an assistant message and reconciles provider usage
        _reconcile_input_tokens: Distributes measured provider input across active estimated messages
        add_system_message: Appends a system message
        add_tool_result: Appends tool output and structured replay metadata linked to the preceding message
        add_worked_message: Appends replay metadata for a completed working round
        add_tool_call_message: Appends native tool-call metadata for replay and restoration
        _message_index: Resolves one persisted message identifier to its archive index
        validate_compressions: Validates persisted compression boundaries and round counts
        latest_compression: Returns the newest compression record
        active_start_index: Returns the archive index after the active compression boundary
        active_messages: Returns messages after the latest compression boundary
        active_compression_tokens: Estimates summary tokens with the latest conversation model
        legacy_compression_summary: Returns a surviving destructive-compression summary
        _round_boundaries: Returns active message indexes where user rounds begin
        tail_split_index: Finds the start of the requested number of recent rounds
        build_compress_text: Builds the transcript supplied to conversation compression
        _add_compression: Appends one validated compression record
        compress_reset: Records a full active-context compression without deleting history
        compress_reset_partial: Records a partial compression while preserving the raw archive
        _auto_title: Derives a title from the first user message
        models_used: Returns distinct known models in first-use order
        last_model: Returns the most recently used known model
        cache_read_tokens: Returns cache-read tokens across legacy aggregates and full history
        input_tokens: Returns billed input tokens across legacy aggregates and full history
        output_tokens: Returns assistant output tokens across legacy aggregates and full history
        raw_input_tokens: Returns stored input-message tokens across the recoverable archive
        total_tokens: Returns total billed main-agent input and output tokens
        add_subagent_usage: Adds billed subagent tokens to session display accounting
        context_tokens: Returns the best available estimate of the next request context
        assistant_usage: Yields compression-aware accounting for assistant responses
        _compute_cost: Calculates and caches current message costs grouped by model
        total_cost: Returns cost across legacy aggregates and full history
        total_duration: Returns total assistant response duration in current history
        compression_round_count: Returns rounds covered by the latest compression boundary
        message_count: Returns user-round count across recoverable history
        summary: Builds serializable session metadata and accounting totals

Functions:
    _validate_session_id: Validates and normalizes a persisted session identifier
    _usage_rows: Converts messages into normalized accounting rows
    iter_assistant_usage: Yields compression-aware model usage from chronological message rows
"""

import re
import shutil
import time
import uuid
from datetime import datetime

import apis.model_catalog as app_models
import config
from config.logger import logger
from session.compression import CompressionRecord
from session.message import Message
from session.time import format_local
from session.tokens import count_tokens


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
                message.role,
                message.tokens,
                message.model,
                usage,
            )
        )

    return rows


def iter_assistant_usage(rows, compressions=(), base_round_count: int = 0):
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

        if role in ("user", "system", "tool_result", "assistant"):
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
                    summary_tokens = count_tokens(text=summary, model=model)

            all_input = prefix_tokens[index] - prefix_tokens[start] + summary_tokens
            output_tokens = tokens

        yield model, all_input, output_tokens, usage


class Session:
    """Store one conversation and provide message, compression, and accounting operations"""

    def __init__(
        self,
        session_id: str | None = None,
        title: str | None = None,
        working_dir: str | None = None,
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
        self.dir = config.SESSIONS_DIR / self.id

    def copy_history_from(self, source: "Session") -> None:
        """Copy archived dialogue, compression state, and accounting from another session"""
        self.messages = [Message.from_dict(d=message.to_dict()) for message in source.messages]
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
        self.title = source.title
        self._cost_cache = None

    def ensure_dir(self) -> None:
        """Create the session directory when persistence needs it"""
        self.dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _generate_id() -> str:
        """Generate a time-based identifier with a random suffix"""
        now = datetime.now()
        date_part = now.strftime("%Y%m%d_%H%M%S")
        uid_part = uuid.uuid4().hex[:6]
        return f"{date_part}_{uid_part}"

    @staticmethod
    def _make_slug(text: str, max_len: int = 20) -> str:
        """Convert user text into a bounded filesystem-safe slug"""
        s = text.strip().replace("\n", " ").replace("\t", " ")
        # Match one or more characters outside Unicode word characters and hyphens
        s = re.sub(pattern=r"[^\w\-]+", repl="_", string=s, flags=re.UNICODE)
        # Match consecutive underscores created while normalizing the slug
        s = re.sub(pattern=r"_+", repl="_", string=s).strip("_")

        if len(s) > max_len:
            s = s[:max_len].rstrip("_")

        return s or "chat"

    def _rename_for_first_message(self, user_text: str) -> None:
        """Rename a new session from its technical identifier"""
        # Match the generated YYYYMMDD_HHMMSS identifier with a six-digit hexadecimal suffix
        if not re.fullmatch(pattern=r"\d{8}_\d{6}_[0-9a-f]{6}", string=self.id):
            return

        slug = self._make_slug(text=user_text, max_len=20)
        now = datetime.now()
        dt_part = now.strftime("%Y%m%d_%H%M%S")
        new_id = f"{slug}_{dt_part}_{uuid.uuid4().hex[:4]}"
        new_dir = config.SESSIONS_DIR / new_id

        while new_dir.exists() and new_dir != self.dir:
            new_id = f"{slug}_{dt_part}_{uuid.uuid4().hex[:4]}"
            new_dir = config.SESSIONS_DIR / new_id

        try:
            old_dir = self.dir

            if old_dir.exists():
                shutil.move(src=str(old_dir), dst=str(new_dir))

            self.id = new_id
            self.dir = new_dir
            logger.info(f"session renamed: {old_dir.name} → {new_id}")
        except Exception as exc:
            logger.warning(f"session rename failed: {exc}")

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
        is_first_user = not any(m.role == "user" for m in self.messages)
        msg = Message(
            role="user",
            content=content,
            model=model,
            id=self._next_message_id(),
            parent_id=self._last_message_id(),
            attachments=attachments,
        )
        self.messages.append(msg)
        self._cost_cache = None
        self.updated_at = time.time()
        self._auto_title(user_text=content)

        if is_first_user:
            self._rename_for_first_message(user_text=content)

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
        )

        if usage:
            inp = int(usage.get("input") or 0)

            if inp > 0:
                self.last_provider_input = inp

            self._reconcile_input_tokens(real_input=inp, model=model)

        self._last_assistant_tokens = msg.tokens
        self.messages.append(msg)
        self._cost_cache = None
        self.updated_at = time.time()
        return msg

    def _reconcile_input_tokens(self, real_input: int, model: str) -> None:
        """Distribute measured provider input across estimated active input messages

        Assistant output, the current compression summary, and system-prompt tokens
        remain separate because provider input already includes them. Archived messages
        before the latest compression boundary must never be rescaled by a later request.
        """

        if real_input <= 0 or not self.messages:
            return

        active_messages = self.active_messages
        assistant_tokens = sum(m.tokens for m in active_messages if m.role == "assistant")
        compression_tokens = 0
        compression = self.latest_compression

        if compression is not None:
            compression_tokens = count_tokens(text=compression.summary, model=model)
        target_non_assistant = (
            real_input - assistant_tokens - compression_tokens - self.system_prompt_tokens
        )
        heuristic_sum = sum(m.tokens for m in active_messages if m.role != "assistant")

        if target_non_assistant <= 0 or heuristic_sum <= 0:
            return

        ratio = target_non_assistant / heuristic_sum

        if abs(ratio - 1.0) < 0.02:
            return

        for message in active_messages:
            if message.role != "assistant" and message.tokens > 0:
                message.tokens = max(1, round(message.tokens * ratio))

    def add_system_message(self, content: str, model: str = "") -> Message:
        """Append a system message"""
        msg = Message(
            role="system",
            content=content,
            model=model,
            id=self._next_message_id(),
        )
        self.messages.append(msg)
        self._cost_cache = None
        self.updated_at = time.time()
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
        )
        self.messages.append(msg)
        self._cost_cache = None
        self.updated_at = time.time()
        return msg

    def add_worked_message(self, content: str, model: str = "") -> Message:
        """Append replay metadata for a completed working round"""
        msg = Message(
            role="worked",
            content=content,
            model=model,
            id=self._next_message_id(),
        )
        self.messages.append(msg)
        self.updated_at = time.time()
        return msg

    def add_tool_call_message(self, content: str, model: str = "") -> Message:
        """Append native tool-call metadata for replay and restoration"""
        msg = Message(
            role="tool_call",
            content=content,
            model=model,
            id=self._next_message_id(),
        )
        self.messages.append(msg)
        self.updated_at = time.time()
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
        total_round_count = legacy_rounds + sum(
            1 for message in self.messages if message.role == "user"
        )

        for compression in self.compressions:
            if compression.id in seen_ids:
                raise ValueError(f"duplicate compression id: {compression.id!r}")

            seen_ids.add(compression.id)
            boundary = self._message_index(message_id=compression.through_message_id)

            if boundary < previous_boundary:
                raise ValueError("compression boundaries must not move backwards")

            covered_rounds = legacy_rounds + sum(
                1 for message in self.messages[: boundary + 1] if message.role == "user"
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

        return count_tokens(text=compression.summary, model=self.last_model)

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
        ]

    def tail_split_index(self, keep_recent_rounds: int) -> int:
        """Find the start of the requested number of recent active user rounds"""
        bounds = self._round_boundaries()

        if len(bounds) <= keep_recent_rounds:
            return 0

        return bounds[len(bounds) - keep_recent_rounds]

    def build_compress_text(self, upto_index: int | None = None) -> str:
        """Build the active transcript supplied to conversation compression"""
        parts: list[str] = []
        start = self.active_start_index

        if upto_index is None:
            end = len(self.messages)
        else:
            end = int(upto_index)

            if end < start or end > len(self.messages):
                raise ValueError(f"compression end index out of active range: {end}")

        compression = self.latest_compression

        if compression is not None:
            parts.append(f"SUMMARY:\n{compression.summary}")
        elif self.legacy_compression_summary:
            parts.append(f"SUMMARY:\n{self.legacy_compression_summary}")

        for msg in self.messages[start:end]:
            if msg.role in ("system", "tool_result", "worked", "tool_call"):
                continue

            if msg.role == "user":
                label = "USER"
            else:
                label = "ASSISTANT"

            parts.append(f"{label}:\n{msg.content}")

        text = "\n\n---\n\n".join(parts)

        if len(text) > 150_000:
            text = text[:75_000] + "\n\n[... middle truncated ...]\n\n" + text[-75_000:]

        return text

    def _add_compression(
        self,
        compressed_text: str,
        through_message_id: str,
        compression_type: str,
        model: str,
    ) -> CompressionRecord:
        """Append one compression record without mutating archived messages"""
        round_count = self.message_count
        latest = self.latest_compression

        if (
            latest is not None
            and latest.through_message_id == through_message_id
            and latest.round_count == round_count
        ):
            raise ValueError("no new messages to compress")

        record = CompressionRecord(
            summary=compressed_text,
            through_message_id=through_message_id,
            compression_type=compression_type,
            round_count=round_count,
            model=model,
        )
        self.compressions.append(record)

        try:
            self.validate_compressions()
        except ValueError:
            self.compressions.pop()
            raise

        self.compression_error = None
        self._cost_cache = None
        self.last_provider_input = 0
        self.updated_at = time.time()
        return record

    def compress_reset(self, compressed_text: str, model: str = "") -> None:
        """Record a full active-context compression without deleting history"""

        if not self.messages:
            raise ValueError("cannot compress an empty session")

        snapshot = self.summary()
        through_message_id = self.messages[-1].id
        logger.info(
            f"session.compress_reset: id={self.id[:16]} msgs={snapshot['messages']} "
            f"cost=${snapshot['total_cost']:.4f} → {len(compressed_text)} chars compressed"
        )
        self._add_compression(
            compressed_text=compressed_text,
            through_message_id=through_message_id,
            compression_type="full",
            model=model,
        )

    def compress_reset_partial(
        self,
        compressed_text: str,
        tail_index: int,
        model: str = "",
    ) -> int:
        """Compress active history before tail_index while preserving the raw archive"""

        if tail_index <= 0:
            self.compress_reset(compressed_text=compressed_text, model=model)
            return 0

        start = self.active_start_index

        if tail_index <= start or tail_index > len(self.messages):
            raise ValueError(f"partial compression boundary out of active range: {tail_index}")

        if tail_index < len(self.messages) and self.messages[tail_index].role != "user":
            raise ValueError("partial compression tail must start at a user round")

        head = self.messages[start:tail_index]
        compressed_msgs = sum(1 for message in head if message.role == "user")
        through_message_id = self.messages[tail_index - 1].id
        logger.info(
            f"session.compress_reset_partial: id={self.id[:16]} head={len(head)} "
            f"tail={len(self.messages) - tail_index} → {len(compressed_text)} chars"
        )
        self._add_compression(
            compressed_text=compressed_text,
            through_message_id=through_message_id,
            compression_type="partial",
            model=model,
        )
        return compressed_msgs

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
    def raw_input_tokens(self) -> int:
        """Return stored input-message tokens across the recoverable archive"""
        return sum(m.tokens for m in self.messages if m.role in ("user", "system", "tool_result"))

    @property
    def total_tokens(self) -> int:
        """Return total billed main-agent input and output tokens"""
        return self.input_tokens + self.output_tokens

    def add_subagent_usage(self, input_tokens: int, output_tokens: int) -> None:
        """Add billed subagent tokens to session display accounting"""
        self.subagent_input_tokens += input_tokens
        self.subagent_output_tokens += output_tokens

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
            compressions=compressions,
            base_round_count=legacy_rounds,
        )

    def _compute_cost(self) -> dict:
        """Calculate and cache current message costs grouped by model"""

        if self._cost_cache is not None:
            return self._cost_cache

        by_model: dict[str, dict] = {}

        for model_raw, all_input, output_tokens, usage in self.assistant_usage():
            model = model_raw or "unknown"

            if model not in by_model:
                by_model[model] = {
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "input_cost": 0.0,
                    "output_cost": 0.0,
                    "cache_read_tokens": 0,
                    "cache_read_billed_tokens": 0.0,
                    "total_cost": 0.0,
                }

            price_in, price_out = app_models.get_pricing(model=model)
            params = app_models.cache_cost_params(usage=usage)
            by_model[model]["input_tokens"] += all_input
            by_model[model]["cache_read_tokens"] += min(all_input, params["cache_read_tokens"])
            by_model[model]["cache_read_billed_tokens"] += (
                min(all_input, params["cache_read_tokens"]) * params["cache_read_factor"]
            )
            by_model[model]["output_tokens"] += output_tokens
            by_model[model]["input_cost"] += app_models.input_cost_with_cache(
                input_tokens=all_input, input_price=price_in, **params
            )
            by_model[model]["output_cost"] += output_tokens * price_out / 1_000_000

        for model in by_model:
            s = by_model[model]
            s["total_cost"] = s["input_cost"] + s["output_cost"]

        self._cost_cache = by_model
        return by_model

    @property
    def total_cost(self) -> float:
        """Return cost across legacy aggregates and full history"""

        if self._compressed_stats:
            base = self._compressed_stats["total_cost"]
        else:
            base = 0.0

        return base + sum(s["total_cost"] for s in self._compute_cost().values())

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

        return base + sum(1 for m in self.messages if m.role == "user")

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
            "created": format_local(ts=self.created_at),
            "updated_at": self.updated_at,
            "updated": format_local(ts=self.updated_at),
            "models": self.models_used,
            "last_model": self.last_model,
            "messages": self.message_count,
            "cache_read_tokens": self.cache_read_tokens,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "subagent_input_tokens": self.subagent_input_tokens,
            "subagent_output_tokens": self.subagent_output_tokens,
            "total_tokens": self.total_tokens,
            "context_tokens": self.context_tokens,
            "total_cost": round(total_cost, 8),
            "total_duration": round(self.total_duration, 2),
            "cost_by_model": cost_by_model,
            "compressed_stats": self._compressed_stats,
        }
