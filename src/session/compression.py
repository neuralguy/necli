"""Define persisted conversation-compression records

Classes:
    CompressionRecord: Stores one compression boundary and its summary
        __init__: Initializes one compression record
        to_dict: Serializes the record for history.json
        from_dict: Validates and deserializes a persisted record
"""

import time
import uuid


class CompressionRecord:
    """Store one compression summary and the message boundary it covers"""

    __slots__ = (
        "compression_type",
        "id",
        "model",
        "round_count",
        "summary",
        "through_message_id",
        "timestamp",
    )

    def __init__(
        self,
        summary: str,
        through_message_id: str,
        compression_type: str,
        round_count: int,
        model: str = "",
        timestamp: float | None = None,
        id: str | None = None,
    ):
        """Initialize one compression record"""

        if compression_type not in {"full", "partial"}:
            raise ValueError(f"invalid compression type: {compression_type!r}")

        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("compression summary must be a non-empty string")

        if not isinstance(through_message_id, str) or not through_message_id:
            raise ValueError("compression through_message_id must be a non-empty string")

        if isinstance(round_count, bool) or not isinstance(round_count, int) or round_count < 0:
            raise ValueError("compression round_count must be a non-negative integer")

        if id is None:
            self.id = uuid.uuid4().hex[:12]
        else:
            self.id = id

        if timestamp is None:
            self.timestamp = time.time()
        else:
            self.timestamp = float(timestamp)

        self.model = str(model or "")
        self.summary = summary
        self.compression_type = compression_type
        self.through_message_id = through_message_id
        self.round_count = round_count

    def to_dict(self) -> dict:
        """Serialize the record for history.json"""
        return {
            "id": self.id,
            "timestamp": self.timestamp,
            "model": self.model,
            "summary": self.summary,
            "type": self.compression_type,
            "through_message_id": self.through_message_id,
            "round_count": self.round_count,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CompressionRecord":
        """Validate and deserialize a persisted compression record"""

        if not isinstance(data, dict):
            raise ValueError("compression record must be an object")

        record_id = data.get("id")

        if not isinstance(record_id, str) or not record_id:
            raise ValueError("compression id must be a non-empty string")

        try:
            timestamp = float(data.get("timestamp"))
        except (TypeError, ValueError) as error:
            raise ValueError(f"invalid compression timestamp: {error}") from error

        return cls(
            id=record_id,
            timestamp=timestamp,
            model=str(data.get("model") or ""),
            summary=data.get("summary"),
            compression_type=data.get("type"),
            through_message_id=data.get("through_message_id"),
            round_count=data.get("round_count"),
        )
