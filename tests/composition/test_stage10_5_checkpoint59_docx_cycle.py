from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from necli.infrastructure.documents.docx.api import (
    GeneratedBlock,
    Run,
    build_blank_docx,
    parse_docx,
    save_docx,
)


def test_docx_generated_text_round_trip_isolated_between_documents():
    initial = build_blank_docx()
    a, b = parse_docx(initial), parse_docx(initial)
    first = save_docx(
        a,
        [{"kind": "generated", "block": GeneratedBlock(type="paragraph", runs=[Run(text="ONE")])}],
    )
    second = save_docx(
        b,
        [{"kind": "generated", "block": GeneratedBlock(type="paragraph", runs=[Run(text="TWO")])}],
    )
    assert first != second
    one, two = parse_docx(first), parse_docx(second)
    assert [r.text for block in one.blocks for r in (block.runs or [])] == ["ONE"]
    assert [r.text for block in two.blocks for r in (block.runs or [])] == ["TWO"]


def test_canonical_docx_cli_processes_multiple_json_commands(tmp_path: Path):
    src = Path(__file__).resolve().parents[2] / "src"
    path = tmp_path / "checkpoint74.docx"
    commands = [
        {"cmd": "new", "out": str(path)},
        {"cmd": "parse", "path": str(path)},
        {"cmd": "quit"},
    ]
    result = subprocess.run(
        [sys.executable, "-m", "necli.infrastructure.documents.docx.cli"],
        input="\n".join(json.dumps(command) for command in commands) + "\n",
        text=True,
        capture_output=True,
        timeout=20,
        env={**os.environ, "PYTHONPATH": str(src)},
    )
    assert result.returncode == 0, result.stderr
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(responses) == 2
    assert responses[0]["ok"] and responses[0]["bytes"] > 0
    assert responses[1]["ok"] and path.is_file()

