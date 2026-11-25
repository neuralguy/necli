from __future__ import annotations

import pytest

from necli.infrastructure.documents.pptx.api import (
    PptxDocument,
    PptxError,
    apply_operations,
    build_render_slide,
    render_svg,
)


def test_added_text_survives_pptx_roundtrip_and_renders():
    doc = PptxDocument.create_blank()
    results = apply_operations(
        document=doc,
        operations=[
            {
                "op": "add_text",
                "slide_index": 0,
                "text": "Roundtrip text",
                "transform": {"x": 10_000, "y": 20_000, "cx": 4_000_000, "cy": 600_000},
            }
        ],
    )
    assert len(results) == 1
    restored = PptxDocument.open_bytes(data=doc.to_bytes())
    assert len(restored.deck.slides) == 1
    assert "Roundtrip text" in render_svg(document=restored, slide_index=0)
    assert build_render_slide(document=restored, slide_index=0)["nodes"]


def test_atomic_failure_rolls_back_edit_without_leaking_to_second_document():
    first = PptxDocument.create_blank()
    second = PptxDocument.create_blank()
    before = first.to_model()
    second_before = second.to_model()
    with pytest.raises(PptxError, match="operation 1"):
        apply_operations(
            document=first,
            operations=[
                {"op": "insert_blank_slide", "slide_index": 1},
                {"op": "not_a_real_operation"},
            ],
        )
    assert first.to_model() == before
    assert second.to_model() == second_before

