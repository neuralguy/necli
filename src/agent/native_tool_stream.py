"""Assemble and seal native tool calls received from a provider stream.

Objects:
    logger - Records ignored chunks that arrive after their tool call is sealed

Classes:
    CallState - Identifies collection, sealing, and execution states for a native tool call
    NativeCall - Stores one streamed native tool call and validates its JSON arguments
        __post_init__ - Initializes the incremental JSON scanner for directly provided arguments
        _scan_json_fragment - Updates JSON structural state from newly received argument text
        append_argument_fragment - Merges a delta or cumulative argument fragment into the call
        is_valid_json - Reports whether the accumulated arguments form a JSON object
        parsed_args - Returns the accumulated JSON object or no value when it is invalid
    NativeToolStreamParser - Collects native tool-call chunks and seals calls ready for execution
        __init__ - Initializes the collection and sealed-call tracking state
        calls - Returns collected calls in first-seen order
        feed - Collects stream chunks and returns newly sealed calls
        finish - Seals every unsealed call when the provider stream ends

Functions:
    merge_argument_fragment - Combines a delta or cumulative argument fragment with prior text
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum, auto

from config.logger import logger


def merge_argument_fragment(current: str, piece: str) -> str:
    """Combine a delta or cumulative argument fragment with prior text"""
    if not piece:
        return current

    if not current:
        return piece

    if piece == current or piece.startswith(current):
        return piece

    return current + piece


class CallState(Enum):
    """Identify the lifecycle state of a streamed native tool call"""

    COLLECTING = auto()
    SEALED = auto()
    EXECUTED = auto()


@dataclass
class NativeCall:
    """Store one native tool call while its fields arrive incrementally"""

    index: int
    id: str = ""
    name: str = ""
    arguments: str = ""
    state: CallState = CallState.COLLECTING
    _json_started: bool = False
    _json_complete: bool = False
    _json_invalid: bool = False
    _json_in_string: bool = False
    _json_escape: bool = False
    _json_stack: list[str] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        """Initialize structural state when arguments were provided directly"""
        if self.arguments:
            self._scan_json_fragment(fragment=self.arguments)

    def _scan_json_fragment(self, fragment: str) -> None:
        """Update JSON structural state without rescanning earlier fragments"""
        if not fragment or self._json_invalid:
            return

        for character in fragment:
            if self._json_complete:
                if not character.isspace():
                    self._json_invalid = True

                continue

            if not self._json_started:
                if character.isspace():
                    continue

                if character != "{":
                    self._json_invalid = True
                    return

                self._json_started = True
                self._json_stack.append("}")
                continue

            if self._json_in_string:
                if self._json_escape:
                    self._json_escape = False
                elif character == "\\":
                    self._json_escape = True
                elif character == '"':
                    self._json_in_string = False

                continue

            if character == '"':
                self._json_in_string = True
            elif character == "{":
                self._json_stack.append("}")
            elif character == "[":
                self._json_stack.append("]")
            elif character in ("}", "]"):
                if not self._json_stack or self._json_stack[-1] != character:
                    self._json_invalid = True
                    return

                self._json_stack.pop()

                if not self._json_stack:
                    self._json_complete = True

    def append_argument_fragment(self, piece: str) -> None:
        """Merge new argument text and scan only the unscanned suffix"""
        if not piece:
            return

        if not self.arguments:
            self.arguments = piece
            self._scan_json_fragment(fragment=piece)
            return

        if piece == self.arguments:
            return

        if piece.startswith(self.arguments):
            suffix = piece[len(self.arguments) :]
            self.arguments = piece
            self._scan_json_fragment(fragment=suffix)
            return

        self.arguments += piece
        self._scan_json_fragment(fragment=piece)

    @property
    def is_valid_json(self) -> bool:
        """Report whether accumulated arguments form a complete JSON object"""
        if (
            not self.arguments
            or not self._json_complete
            or self._json_invalid
            or self._json_in_string
            or self._json_stack
        ):
            return False

        return self.parsed_args() is not None

    def parsed_args(self) -> dict | None:
        """Return accumulated arguments when they contain valid JSON"""
        try:
            return json.loads(s=self.arguments)
        except (json.JSONDecodeError, ValueError):
            return None


class NativeToolStreamParser:
    """Collect native tool chunks and seal calls ready for execution"""

    def __init__(self) -> None:
        """Initialize collection state for one provider response"""
        self._calls: dict[int, NativeCall] = {}
        self._order: list[int] = []
        self._sealed: set[int] = set()
        self._finished = False
        self.late_chunks = 0

    @property
    def calls(self) -> list[NativeCall]:
        """Return calls in the order their indexes first appeared"""
        return [self._calls[index] for index in self._order]

    def feed(self, chunks: list[dict]) -> list[NativeCall]:
        """Collect chunks and return calls that became ready for execution"""
        if self._finished:
            return []

        ready: list[NativeCall] = []

        for chunk in chunks:
            if not isinstance(chunk, dict):
                continue

            index = chunk.get("index", 0)

            if not isinstance(index, int):
                index = 0

            if index in self._sealed:
                self.late_chunks += 1
                logger.debug(
                    f"Native tool stream ignored a late chunk for index {index} "
                    f"after {self.late_chunks} late chunks"
                )
                continue

            if self._order and index > self._order[-1]:
                for previous_index in self._order:
                    if previous_index < index and previous_index not in self._sealed:
                        previous_call = self._calls[previous_index]

                        if previous_call.is_valid_json:
                            previous_call.state = CallState.SEALED
                            self._sealed.add(previous_index)
                            ready.append(previous_call)

            if index not in self._calls:
                self._calls[index] = NativeCall(index=index)
                self._order.append(index)

            call = self._calls[index]
            name = chunk.get("name")
            call_id = chunk.get("id")
            arguments = chunk.get("args")

            if name and not call.name:
                call.name = str(name)

            if call_id and not call.id:
                call.id = str(call_id)

            if isinstance(arguments, str) and arguments:
                call.append_argument_fragment(piece=arguments)
            elif isinstance(arguments, dict):
                call.append_argument_fragment(
                    piece=json.dumps(obj=arguments, ensure_ascii=False)
                )

            if (
                call.state is CallState.COLLECTING
                and call.name
                and call.is_valid_json
                and index not in self._sealed
            ):
                call.state = CallState.SEALED
                self._sealed.add(index)
                ready.append(call)

        return ready

    def finish(self) -> list[NativeCall]:
        """Seal every remaining call after the provider stream ends"""
        self._finished = True
        ready: list[NativeCall] = []

        for index in self._order:
            if index not in self._sealed:
                call = self._calls[index]
                call.state = CallState.SEALED
                self._sealed.add(index)
                ready.append(call)

        if self.late_chunks:
            logger.info(
                f"Native tool stream finished after ignoring {self.late_chunks} late chunks"
            )

        return ready
