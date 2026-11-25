import json
from unittest.mock import Mock

import pytest

from necli.core.models.archive import ArchivedMapping, ArchiveReference
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent.render_store import RenderItem, RenderStore


class PayloadTokenCounter:
    """Count payload text deterministically across serialized block shapes"""

    def count(self, *, text, model=""):
        """Use the payload's text length as its token budget"""
        return len(json.loads(s=text)["text"])


@pytest.mark.parametrize(
    ("texts", "budget", "expected_start"),
    [([], 10, 0), (["one", "two"], 10, 0), (["old", "abcd", "efghij"], 10, 1),
     (["old", "abcde", "fghijk"], 10, 2), (["old", "oversized latest block"], 3, 1)],
)
def test_tail_keeps_whole_recent_blocks_without_mutating_history(texts, budget, expected_start):
    """Preserve order, exact budget boundaries and a whole oversized newest block"""
    store = RenderStore()

    for text in texts:
        store.add_user(text=text)

    original = list(store.items)
    tail = store.tail(token_counter=PayloadTokenCounter(), max_tokens=budget)

    if expected_start:
        assert tail.items[0].kind == "replay_tail_omitted"
        assert tail.items[0].payload == {"count": expected_start}
        selected = tail.items[1:]
    else:
        selected = tail.items

    assert selected == original[expected_start:]
    assert store.items == original


@pytest.mark.parametrize("archived", [False, True])
def test_tail_keeps_tool_calls_results_and_scan_groups_whole(archived):
    """Select structured tool blocks together without splitting call-result pairs"""
    store = RenderStore()
    store.add_user(text="old question")
    call = ToolCall(id="read-call", command="read", tool_name="read", args={"path": "file.txt"})
    result = ToolResult(name="read", status="ok", output="file contents", source_call_id="read-call")
    store.add_tool(call=call, result=result)
    store.add_scan_group(pairs=[(call, result)])
    expected = [item.to_dict() for item in store.items[1:]]
    counter = Mock()
    counter.count.return_value = 5

    if archived:
        for index, item in enumerate(store.items):
            item.payload = ArchivedMapping(
                metadata={},
                reference=ArchiveReference(
                    session_id="session", key=str(index), read=Mock(return_value=item.payload),
                ),
            )

    tail = store.tail(token_counter=counter, max_tokens=10)
    assert [item.to_dict() for item in tail.items[1:]] == expected
    assert tail.items[0].payload == {"count": 1}
    assert counter.count.call_args_list[0].kwargs == {
        "text": json.dumps(obj=expected[1]["payload"], ensure_ascii=False),
    }


def test_tail_reads_only_recent_archive_payloads_and_boundary_block():
    """Stop archive reads at the first excluded block and preserve lazy source items"""
    reads = []
    payloads = {"0": {"text": "old"}, "1": {"text": "boundary"}, "2": {"text": "new"}}

    def read(*, session_id, key):
        """Record real archive lookup arguments without loading earlier content"""
        reads.append((session_id, key))
        return payloads[key]

    store = RenderStore()

    for key in payloads:
        store.items.append(RenderItem(
            kind="user", payload=ArchivedMapping(
                metadata={}, reference=ArchiveReference(session_id="session", key=key, read=read),
            ),
        ))

    original = list(store.items)
    tail = store.tail(token_counter=PayloadTokenCounter(), max_tokens=5)
    assert reads == [("session", "2"), ("session", "1")]
    assert tail.items[0].payload == {"count": 2}
    assert tail.items[1] is original[2]
    assert store.items == original
    assert all(isinstance(item.payload, ArchivedMapping) for item in store.items)


def test_tail_does_not_charge_or_load_unreplayed_slash_output():
    """Keep slash output out of token accounting and lazy archive reads"""
    store = RenderStore()
    store.add_user(text="question")
    forbidden = Mock(side_effect=AssertionError("slash output must not be read"))
    store.items.append(RenderItem(
        kind="raw_console", payload=ArchivedMapping(
            metadata={}, reference=ArchiveReference(session_id="session", key="slash", read=forbidden),
        ),
    ))
    assert store.tail(token_counter=PayloadTokenCounter(), max_tokens=8) is store
    forbidden.assert_not_called()


def test_tail_preserves_oversized_latest_block_after_slash_output():
    """Retain the newest visible block even when hidden slash output follows it"""
    store = RenderStore()
    store.add_user(text="old")
    latest = store.add_assistant_block(text="oversized latest block")
    store.add(kind="raw_console", payload={"text": "slash output"})
    tail = store.tail(token_counter=PayloadTokenCounter(), max_tokens=3)
    assert tail.items[0].payload == {"count": 1}
    assert tail.items[1] is latest
