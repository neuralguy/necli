import time

from necli.core.models.session import CompressionBoundary


class CompressionService:
    """Operate on one conversation archive"""

    def __init__(self, *, session):
        """Store the aggregate"""
        self.session = session

    def build_compress_text(self, upto_index: int | None = None) -> str:
        """Build the active compression transcript"""
        session = self.session
        start = session.active_start_index
        end = len(session.messages)

        if upto_index is not None:
            end = int(upto_index)

            if end < start or end > len(session.messages):
                raise ValueError(f"compression end index out of active range: {end}")

        parts = []
        compression = session.latest_compression

        if compression is not None:
            parts.append(f"SUMMARY:\n{compression.summary}")
        elif session.legacy_compression_summary:
            parts.append(f"SUMMARY:\n{session.legacy_compression_summary}")

        paths: dict[str, None] = {}

        for message in session.messages[start:end]:
            if message.role not in ("user", "assistant"):
                continue

            label = "ASSISTANT"

            if message.role == "user":
                label = "USER"

                for attachment in message.attachments:
                    if attachment.get("path"):
                        paths[attachment["path"]] = None

            parts.append(f"{label}:\n{message.content}")

        text = "\n\n---\n\n".join(parts)

        if len(text) > 150_000:
            text = text[:75_000] + "\n\n[... middle truncated ...]\n\n" + text[-75_000:]

        if paths:
            uploaded_files = "\n".join(f"- {path}" for path in paths)
            text = f"{text}\n\n## Attached files\n{uploaded_files}"

        return text

    def compress_reset(self, compressed_text: str, model: str = "") -> None:
        """Record a full compression boundary"""
        if not self.session.messages:
            raise ValueError("cannot compress an empty session")

        self._record(compressed_text=compressed_text, tail_index=len(self.session.messages), model=model, compression_type="full")

    def compress_reset_partial(self, compressed_text: str, tail_index: int, model: str = "") -> int:
        """Record a partial compression boundary"""
        if tail_index <= 0:
            self.compress_reset(compressed_text=compressed_text, model=model)
            return 0

        return self._record(compressed_text=compressed_text, tail_index=tail_index, model=model, compression_type="partial")

    def _record(self, *, compressed_text: str, tail_index: int, model: str, compression_type: str) -> int:
        """Validate and append one compression record"""
        session = self.session
        start = session.active_start_index
        if tail_index <= 0 or tail_index > len(session.messages):
            raise ValueError(f"partial compression boundary out of active range: {tail_index}")

        if tail_index < len(session.messages) and session.messages[tail_index].role != "user":
            raise ValueError("partial compression tail must start at a user round")

        through_message_id = session.messages[tail_index - 1].id
        latest = session.latest_compression

        if latest is not None and latest.through_message_id == through_message_id and latest.round_count == session.message_count:
            raise ValueError("no new messages to compress")

        if tail_index <= start:
            raise ValueError(f"partial compression boundary out of active range: {tail_index}")

        record = CompressionBoundary(summary=compressed_text, through_message_id=through_message_id, compression_type=compression_type, round_count=session.message_count, model=model)
        session.compressions.append(record)

        try:
            session.validate_compressions()
        except ValueError:
            session.compressions.pop()
            raise

        session.compression_error = None
        session._cost_cache = None
        session.last_provider_input = 0
        session.updated_at = time.time()
        return sum(
            1 for message in session.messages[start:tail_index]
            if message.role == "user" and not message.synthetic
        )
