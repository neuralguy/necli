from __future__ import annotations

from necli.application.agent.native_tool_stream import NativeToolStreamParser


def _chunk(index: int, name: str = "", args=None, call_id: str = "") -> dict:
    """Build one native tool-call chunk"""
    chunk: dict = {"index": index}

    if name:
        chunk["name"] = name

    if args is not None:
        chunk["args"] = args

    if call_id:
        chunk["id"] = call_id

    return chunk


def test_delta_arguments_split_and_merge():
    """Assert split delta fragments accumulate into one JSON object"""
    parser = NativeToolStreamParser()
    parser.feed(chunks=[_chunk(index=0, name="shell", args='{"comm')])
    ready = parser.feed(chunks=[_chunk(index=0, args='and": "echo hi"}')])

    assert len(ready) == 1
    assert ready[0].arguments == '{"command": "echo hi"}'
    assert ready[0].parsed_args() == {"command": "echo hi"}


def test_cumulative_arguments_replace_prefix():
    """Assert cumulative fragments replace the matching prefix"""
    parser = NativeToolStreamParser()
    parser.feed(chunks=[_chunk(index=0, name="shell", args='{"command')])
    ready = parser.feed(chunks=[_chunk(index=0, args='{"command": "ls"}')])

    assert ready[0].arguments == '{"command": "ls"}'
    assert ready[0].parsed_args() == {"command": "ls"}


def test_duplicate_arguments_are_ignored():
    """Assert a repeated identical fragment is ignored"""
    parser = NativeToolStreamParser()
    parser.feed(chunks=[_chunk(index=0, name="shell", args='{"a": 1}')])
    parser.feed(chunks=[_chunk(index=0, args='{"a": 1}')])

    assert parser.calls[0].arguments == '{"a": 1}'


def test_args_dict_serialized():
    """Assert dict arguments serialize into accumulated JSON"""
    parser = NativeToolStreamParser()
    ready = parser.feed(chunks=[_chunk(index=0, name="read", args={"path": "x.py"})])

    assert ready[0].parsed_args() == {"path": "x.py"}


def test_out_of_order_indexes_seal_ready_calls():
    """Assert a later index seals earlier valid calls and returns only its own call"""
    parser = NativeToolStreamParser()
    parser.feed(chunks=[_chunk(index=0, name="shell", args='{"command": "echo one"}')])
    ready = parser.feed(chunks=[_chunk(index=1, name="shell", args='{"command": "echo two"}')])

    assert [call.index for call in ready] == [1]
    assert [call.state.name for call in parser.calls] == ["SEALED", "SEALED"]
    assert [call.index for call in parser.calls] == [0, 1]


def test_late_chunks_after_seal_are_ignored():
    """Assert chunks for sealed calls are counted and dropped"""
    parser = NativeToolStreamParser()
    parser.feed(chunks=[_chunk(index=0, name="shell", args='{"command": "echo"}')])
    parser.feed(chunks=[_chunk(index=1, name="shell", args='{"command": "two"}')])
    parser.feed(chunks=[_chunk(index=0, args=" trailing")])

    assert parser.late_chunks == 1
    assert parser.calls[0].arguments == '{"command": "echo"}'


def test_finish_seals_unsealed_calls():
    """Assert finish seals every remaining call in first-seen order"""
    parser = NativeToolStreamParser()
    parser.feed(chunks=[_chunk(index=0, name="shell", args='{"command')])
    ready = parser.finish()

    assert [call.index for call in ready] == [0]
    assert parser.calls[0].parsed_args() is None


def test_feed_after_finish_returns_empty():
    """Assert feeding after finish returns nothing"""
    parser = NativeToolStreamParser()
    parser.finish()
    ready = parser.feed(chunks=[_chunk(index=0, name="shell", args='{"command": "ls"}')])

    assert ready == []


def test_invalid_json_never_seals_early():
    """Assert invalid partial JSON keeps the call collecting"""
    parser = NativeToolStreamParser()
    parser.feed(chunks=[_chunk(index=0, name="shell", args='{"command": "echo')])

    assert parser.calls[0].state.name == "COLLECTING"

    ready = parser.feed(chunks=[_chunk(index=0, args=' hi"}')])
    assert len(ready) == 1
