"""Read text files, directories, images, tables, office documents, and PDFs

Constants:
    _TABLE_HEAD_ROWS - Defines how many leading data rows remain visible in truncated tables
    _TABLE_TAIL_ROWS - Defines how many trailing rows remain visible in truncated tables
    _TABLE_TRUNCATE_THRESHOLD - Defines when table output is truncated
    _TABLE_SHOWN_ROWS - Stores the number of rows displayed in truncated table output


Functions:
    _collect_limited_rows - Retains complete small tables or the visible ends of large tables
    _rows_to_markdown - Renders retained table rows as Markdown
    _read_csv - Reads CSV or TSV content as a Markdown table
    _read_excel - Reads every Excel worksheet as a Markdown table
    _read_pdf - Reads PDF text and tables as Markdown-like content

    _slice_lines - Applies an offset and limit to text content
    _read_file_content - Reads and records text or extracted file content
    read - Reads one validated file or directory
"""

from __future__ import annotations

import csv
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

import pdfplumber
import pymupdf
from openpyxl import load_workbook

from agent.workspace import resolve_path
from config.logger import logger
from tools.files.docx_tool import read_docx_compact
from tools.files.pptx_tool import read_pptx_compact
from tools.runtime.models import ToolCall, ToolResult

_TABLE_HEAD_ROWS = 100
_TABLE_TAIL_ROWS = 50
_TABLE_TRUNCATE_THRESHOLD = 200
_TABLE_SHOWN_ROWS = _TABLE_HEAD_ROWS + _TABLE_TAIL_ROWS + 1


def _collect_limited_rows(
    row_iter: Iterable[Iterable[Any]],
) -> tuple[list[list[str]], int]:
    """Retain every row of a small table or the leading and trailing rows of a large table"""
    head: list[list[str]] = []
    tail: deque[list[str]] = deque(maxlen=_TABLE_TAIL_ROWS)
    total = 0

    for raw in row_iter:
        total += 1
        row: list[str] = []
        for cell in raw:
            if cell is None:
                row.append("")
            else:
                row.append(str(cell))

        if len(head) <= _TABLE_TRUNCATE_THRESHOLD:
            head.append(row)
        else:
            tail.append(row)

    if total <= _TABLE_TRUNCATE_THRESHOLD:
        return head, total

    trailing_rows = deque(head[_TABLE_HEAD_ROWS + 1 :], maxlen=_TABLE_TAIL_ROWS)
    trailing_rows.extend(tail)
    return head[: _TABLE_HEAD_ROWS + 1] + list(trailing_rows), total


def _rows_to_markdown(rows: list[list[str]], total: int) -> str:
    """Render retained table rows as Markdown with a truncation marker when needed"""
    if not rows:
        return "(empty)"

    if total > _TABLE_TRUNCATE_THRESHOLD:
        display_rows: list[list[str] | None] = [
            *rows[: _TABLE_HEAD_ROWS + 1],
            None,
            *rows[-_TABLE_TAIL_ROWS:],
        ]
    else:
        display_rows = list(rows)

    markdown_lines: list[str] = []
    for index, row in enumerate(display_rows):
        if row is None:
            skipped = total - _TABLE_SHOWN_ROWS
            markdown_lines.append(f"| ... ({skipped} rows skipped) ... |")
            continue

        markdown_lines.append(f"| {' | '.join(cell.strip() for cell in row)} |")
        if index == 0:
            markdown_lines.append(f"| {' | '.join('---' for _ in row)} |")

    result = "\n".join(markdown_lines)
    if total > _TABLE_TRUNCATE_THRESHOLD:
        result += f"\n\n(Showing {_TABLE_SHOWN_ROWS} of {total} rows)"

    return result


def _read_csv(path: Path) -> str:
    """Read a CSV or TSV file and return its content as a Markdown table"""
    if path.suffix.lower() == ".tsv":
        delimiter = "\t"
    else:
        delimiter = ","

    with path.open(encoding="utf-8", errors="replace", newline="") as file:
        rows, total = _collect_limited_rows(row_iter=csv.reader(file, delimiter=delimiter))

    if not rows:
        return "(empty file)"

    return _rows_to_markdown(rows=rows, total=total)


def _read_excel(path: Path) -> str:
    """Read every Excel worksheet and return its content as Markdown tables"""
    workbook = load_workbook(filename=path, read_only=True, data_only=True)
    try:
        parts: list[str] = []
        for sheet_name in workbook.sheetnames:
            worksheet = workbook[sheet_name]
            rows, total = _collect_limited_rows(row_iter=worksheet.iter_rows(values_only=True))

            if not rows:
                parts.append(f"## Sheet: {sheet_name}\n\n(empty sheet)")
                continue

            parts.append(f"## Sheet: {sheet_name}\n\n{_rows_to_markdown(rows=rows, total=total)}")

        return "\n\n".join(parts)
    finally:
        workbook.close()


def _read_pdf(path: Path) -> str:
    """Read PDF text with PyMuPDF and extracted tables with pdfplumber"""
    parts: list[str] = []
    with pymupdf.open(path) as document, pdfplumber.open(path) as table_document:
        metadata = document.metadata
        if metadata is None:
            metadata = {}

        header_parts = [f"pages: {document.page_count}"]
        title = metadata.get("title", "").strip()
        author = metadata.get("author", "").strip()
        if title:
            header_parts.append(f"title: {title}")

        if author:
            header_parts.append(f"author: {author}")

        parts.append(f"[PDF · {' · '.join(header_parts)}]")

        for page_index in range(document.page_count):
            page = document.load_page(page_index)
            page_parts = [f"## Page {page_index + 1}"]
            text = cast(str, page.get_text("text", sort=True)).strip()
            if text:
                page_parts.append(text)

            for table_index, table in enumerate(
                table_document.pages[page_index].extract_tables(), start=1
            ):
                if not table:
                    continue

                normalized_rows: list[list[str]] = []
                for row in table:
                    normalized_row: list[str] = []
                    for cell in row:
                        if cell is None:
                            normalized_row.append("")
                        else:
                            normalized_row.append(cell.replace("\n", " ").strip())
                    normalized_rows.append(normalized_row)

                if not normalized_rows or not normalized_rows[0]:
                    continue

                width = max(len(row) for row in normalized_rows)
                for row in normalized_rows:
                    row.extend([""] * (width - len(row)))

                markdown_rows = [f"\n### Table {page_index + 1}.{table_index}"]
                markdown_rows.append(f"| {' | '.join(normalized_rows[0])} |")
                markdown_rows.append(f"| {' | '.join('---' for _ in range(width))} |")
                for row in normalized_rows[1:]:
                    markdown_rows.append(f"| {' | '.join(row)} |")

                page_parts.append("\n".join(markdown_rows))

            parts.append("\n\n".join(page_parts))

    return "\n\n".join(parts)


def _slice_lines(
    content: str,
    offset: int,
    limit: int,
) -> tuple[str, int, int, int, bool]:
    """Apply a one-based offset and line limit to text content"""
    lines = content.splitlines()
    total = len(lines)
    if total == 0:
        return "", 0, 0, 0, True

    if offset > total:
        raise ValueError(f"Line offset {offset} is out of bounds for {total} lines")

    end = min(offset + limit - 1, total)
    full_content = offset == 1 and end == total
    if full_content:
        body = content
    else:
        selected = lines[offset - 1 : end]
        body = "\n".join(
            f"{line_number}: {line}" for line_number, line in enumerate(selected, start=offset)
        )

    return body, offset, end, total, full_content


def _read_file_content(
    path: Path,
    offset: int,
    limit: int,
    command: str,
) -> ToolResult:
    """Read text or extracted file content with the reader selected from its extension"""
    suffix = path.suffix.lower()
    file_format = "text"
    if suffix:
        file_format = suffix[1:]

    try:
        match suffix:
            case ".csv" | ".tsv":
                content = _read_csv(path=path)
            case ".xlsx" | ".xls" | ".xlsm" | ".xlsb":
                file_format = "excel"
                content = _read_excel(path=path)
            case ".pdf":
                content = _read_pdf(path=path)
            case ".docx":
                content = read_docx_compact(path=path)
            case ".pptx":
                content = read_pptx_compact(path=path)
            case _:
                content = path.read_text(encoding="utf-8", errors="replace")

        body, start, end, total, full_content = _slice_lines(
            content=content,
            offset=offset,
            limit=limit,
        )
        if full_content:
            output = f"[{path} · {file_format} · {total} lines]\n{body}"
        else:
            output = f"[{path} lines {start}-{end} of {total}]\n{body}"

        return ToolResult(
            name="read",
            status="ok",
            output=output,
            exit_code=0,
            command=command,
            full_content=full_content,
        )
    except Exception as error:
        return ToolResult(
            name="read",
            status="error",
            output=f"Error reading {file_format}: {error}",
            exit_code=1,
            command=command,
        )


def read(call: ToolCall) -> ToolResult:
    """Read one validated file or directory with a one-based offset and line limit"""
    path_str = call.args["path"]
    offset = call.args["offset"]
    limit = call.args["limit"]
    command = call.command
    path = resolve_path(path=path_str)
    if not path.exists():
        logger.debug(f"read: file not found path={path_str}")
        return ToolResult(
            name="read",
            status="error",
            output=f"File not found: {path}",
            exit_code=1,
            command=command,
        )

    if path.is_dir():
        try:
            entries = sorted(path.iterdir())
        except OSError as error:
            return ToolResult(
                name="read",
                status="error",
                output=f"Read error: {error}",
                exit_code=1,
                command=command,
            )

        names: list[str] = []
        for entry in entries:
            if entry.is_dir():
                names.append(f"{entry.name}/")
            else:
                names.append(entry.name)

        listing = "\n".join(names)
        return ToolResult(
            name="read",
            status="ok",
            output=f"[{path_str} · directory]\n{listing}",
            exit_code=0,
            command=command,
            full_content=True,
        )

    suffix = path.suffix.lower()
    if suffix in {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".bmp",
        ".tiff",
        ".tif",
        ".ico",
        ".svg",
    }:
        return ToolResult(
            name="read",
            status="ok",
            output=f"[image: {path_str} · {suffix} — will be sent as image]",
            exit_code=0,
            command=command,
            image_path=path,
            full_content=True,
        )

    return _read_file_content(
        path=path,
        offset=offset,
        limit=limit,
        command=command,
    )
