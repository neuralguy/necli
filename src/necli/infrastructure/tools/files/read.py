from __future__ import annotations

import csv
import json
from collections.abc import Iterable
from contextlib import ExitStack
from io import StringIO
from pathlib import Path
from typing import Any, Literal, cast

from necli.application.workspace_context import SandboxDenied, checked_path, resolve_path
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.persistence.session_payloads import SessionPayloads
from necli.infrastructure.tools.files.docx_tool import read_docx_compact
from necli.infrastructure.tools.files.pptx_tool import read_pptx_compact
from necli.infrastructure.tools.runtime.catalog import RegisteredTool


def _rows_to_markdown(row_iter: Iterable[Iterable[Any]]) -> str:
    """Render every table row as Markdown without omitting cells or rows"""
    markdown_lines: list[str] = []

    for index, raw in enumerate(iterable=row_iter):
        row: list[str] = []

        for cell in raw:
            if cell is None:
                row.append("")
            else:
                row.append(str(cell).strip())

        markdown_lines.append(f"| {' | '.join(row)} |")

        if index == 0:
            markdown_lines.append(f"| {' | '.join('---' for _ in row)} |")

    return "\n".join(markdown_lines)


def _read_csv(path: Path) -> str:
    """Read a CSV or TSV file and return its content as a Markdown table"""
    if path.suffix.lower() == ".tsv":
        delimiter = "\t"
    else:
        delimiter = ","

    with path.open(encoding="utf-8", errors="replace", newline="") as file:
        content = _rows_to_markdown(row_iter=csv.reader(file, delimiter=delimiter))

    if not content:
        return "(empty file)"

    return content


def _read_excel(path: Path) -> str:
    """Read every Excel worksheet and return its content as Markdown tables"""
    from openpyxl import load_workbook

    workbook = load_workbook(filename=path, read_only=True, data_only=True)
    try:
        parts: list[str] = []
        for sheet_name in workbook.sheetnames:
            worksheet = workbook[sheet_name]
            content = _rows_to_markdown(row_iter=worksheet.iter_rows(values_only=True))

            if not content:
                parts.append(f"## Sheet: {sheet_name}\n\n(empty sheet)")
                continue

            parts.append(f"## Sheet: {sheet_name}\n\n{content}")

        return "\n\n".join(parts)
    finally:
        workbook.close()


def _read_notebook(path: Path) -> str:
    """Read the source of each notebook cell without its metadata or outputs"""
    with path.open(encoding="utf-8") as file:
        cells = json.load(fp=file)["cells"]

    if not isinstance(cells, list):
        raise ValueError("Notebook cells must be a list")

    blocks: list[str] = []

    for index, cell in enumerate(iterable=cells, start=1):
        source = cell["source"]

        if isinstance(source, list):
            source = "".join(source)

        lines = [f"Cell {index}:", *source.splitlines()]
        blocks.append("\n".join(lines))

    return "\n\n".join(blocks)


def _keep_pdf_font_diagnostic(record: Any) -> bool:
    """Keep font diagnostics other than the handled FontBBox fallback warning"""
    return record.levelname != "WARNING" or record.msg != (
        "Could not get FontBBox from font descriptor because %r cannot be parsed as 4 floats"
    )


def _read_pdf(path: Path) -> str:
    """Read PDF text with PyMuPDF and extracted tables with pdfplumber"""
    import pdfplumber
    import pymupdf
    from pdfminer import pdffont

    pdffont.log.addFilter(filter=_keep_pdf_font_diagnostic)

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
    content: Iterable[str],
    offset: int,
    limit: int,
    numbering: Literal["always", "partial", "none"] = "partial",
) -> tuple[str, int, int, int, bool]:
    """Count source lines while retaining only the requested interval"""
    selected: list[str] = []
    total = 0

    for raw_line in content:
        for line in raw_line.splitlines(keepends=True):
            total += 1

            if offset < total <= offset + limit:
                selected.append(line)

    if total == 0:
        return "", 0, 0, 0, True

    if offset >= total:
        raise ValueError(f"Line offset {offset} is out of bounds for {total} lines")

    start = offset + 1
    end = min(offset + limit, total)
    full_content = offset == 0 and end == total

    if numbering == "none":
        body = "\n".join(line.splitlines()[0] for line in selected)
    elif full_content and numbering == "partial":
        body = "".join(selected)
    else:
        body = "\n".join(
            f"{line_number}: {line.splitlines()[0]}"
            for line_number, line in enumerate(iterable=selected, start=start)
        )

    return body, start, end, total, full_content


_IMAGE_SUFFIXES = (".bmp", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp")
_TEXT_SUFFIXES = (
    ".asm", ".bat", ".c", ".cc", ".cfg", ".clj", ".cmake", ".conf", ".cpp", ".cs", ".css", ".cxx",
    ".dart", ".diff", ".env", ".erl", ".ex", ".exs", ".fish", ".go", ".gradle", ".groovy", ".h", ".hpp",
    ".hs", ".htm", ".html", ".ini", ".java", ".js", ".json", ".jsonc", ".jsonl", ".jsx", ".kt", ".kts",
    ".lock", ".log", ".lua", ".m", ".md", ".mdx", ".mjs", ".mm", ".patch", ".php", ".pl", ".properties",
    ".ps1", ".py", ".pyi", ".r", ".rb", ".rs", ".rst", ".scala", ".scss", ".service", ".sh", ".sql", ".srt",
    ".svelte", ".svg", ".swift", ".tex", ".tf", ".toml", ".ts", ".tsx", ".txt", ".vue", ".xml", ".yaml", ".yml", ".zig",
)
_TEXT_FILENAMES = (
    ".bashrc", ".dockerignore", ".editorconfig", ".env", ".env.example", ".env.local", ".gitattributes",
    ".gitconfig", ".gitignore", ".npmrc", ".python-version", ".zshrc",
)
_EXTRACTORS = {
    ".csv": _read_csv,
    ".docx": read_docx_compact,
    ".ipynb": _read_notebook,
    ".pdf": _read_pdf,
    ".pptx": read_pptx_compact,
    ".tsv": _read_csv,
    ".xlsm": _read_excel,
    ".xlsx": _read_excel,
}


def _read_file_content(
    path: Path,
    path_str: str,
    display_path: str,
    suffix: str,
    offset: int,
    limit: int,
    command: str,
) -> ToolResult:
    """Read text or extracted file content with the reader selected from its format"""
    file_format = "text"
    numbering: Literal["always", "partial", "none"] = "always"

    if suffix:
        file_format = suffix[1:]

    try:
        with ExitStack() as stack:
            extractor = _EXTRACTORS.get(suffix)

            if path.name == "history.json" and (path.parent / "payloads").is_dir():
                data = json.loads(s=path.read_text(encoding="utf-8"))
                payloads = SessionPayloads(root=path.parent.parent)
                data = payloads.materialize(session_id=path.parent.name, value=data)
                content = StringIO(initial_value=json.dumps(obj=data, ensure_ascii=False, indent=2))
                offset = 0
                numbering = "partial"
            elif extractor is not None:
                if extractor is _read_excel:
                    file_format = "excel"
                elif extractor is _read_notebook:
                    numbering = "none"

                content = StringIO(initial_value=extractor(path=path))
            else:
                content = stack.enter_context(cm=path.open(encoding="utf-8", errors="replace"))

            body, start, end, total, full_content = _slice_lines(
                content=content,
                offset=offset,
                limit=limit,
                numbering=numbering,
            )

        line_count = min(total, end - start + 1)

        if total == 0:
            output = f"Read file {display_path}, 0 lines:"
        elif full_content:
            output = f"Read file {display_path}, lines {start}-{end}:\n{body}"
        else:
            output = f"Read file {display_path}, {line_count} lines of {total}:\n{body}"

        return ToolResult(
            name="read",
            status="ok",
            output=output,
            exit_code=0,
            command=command,
            full_content=full_content,
            result_kind="file_content",
            data={"path": path_str, "line_count": line_count},
            effects=(
                ResourceEffect(
                    kind="read",
                    resource=path_str,
                    start=start,
                    end=end,
                    metadata={"resource_type": "filesystem"},
                ),
            ),
        )
    except Exception as error:
        return ToolResult(
            name="read",
            status="error",
            output=f"Error reading {file_format}: {error}",
            exit_code=1,
            command=command,
        )


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Assess a read-only filesystem operation"""
    path = call.args["path"]
    return PermissionRequest(risk=RiskAssessment(level="read_only", facts=("Reads filesystem content",)), operation="read", resources=(path,), parameters={"path": path})


def read_path(*, path: Path, path_str: str, offset: int, limit: int, command: str, display_path: str) -> ToolResult:
    """Read a literal filesystem path using the shared format readers"""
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
            try:
                target = checked_path(path=entry)
            except SandboxDenied:
                continue

            if target.is_dir():
                names.append(f"{entry.name}/")
            else:
                names.append(entry.name)

        try:
            listing, start, end, total, full_content = _slice_lines(
                content=StringIO(initial_value="\n".join(names)), offset=offset, limit=limit
            )
        except ValueError as error:
            return ToolResult(
                name="read",
                status="error",
                output=f"Read error: {error}",
                exit_code=1,
                command=command,
            )

        if total == 0:
            output = f"Read directory {path_str}, 0 elements:"
        elif full_content:
            output = f"Read directory {path_str}, {total} elements:\n{listing}"
        else:
            output = f"Read directory {path_str}, elements {start}-{end} of {total}:\n{listing}"

        return ToolResult(
            name="read",
            status="ok",
            output=output,
            exit_code=0,
            command=command,
            full_content=full_content,
            result_kind="file_content",
            data={"path": path_str, "line_count": min(total, end - start + 1)},
            effects=(ResourceEffect(kind="read", resource=path_str, start=start, end=end, metadata={"resource_type": "filesystem"}),),
        )

    suffix = path.suffix.lower()

    if suffix in _IMAGE_SUFFIXES:
        return ToolResult(
            name="read",
            status="ok",
            output=f"[image: {path_str} · {suffix} — will be sent as image]",
            exit_code=0,
            command=command,
            image_path=path,
            full_content=True,
            result_kind="file_content",
            data={"path": path_str},
            effects=(ResourceEffect(kind="read", resource=path_str, metadata={"resource_type": "filesystem"}),),
        )

    if (
        (suffix or path.name.startswith("."))
        and suffix not in _EXTRACTORS
        and suffix not in _TEXT_SUFFIXES
        and path.name.lower() not in _TEXT_FILENAMES
    ):
        message = f"Unknown file format: {suffix or path.name}"

        if suffix in (".xls", ".xlsb"):
            message = f"{message}. Excel format {suffix} is not supported. To convert the file, use .xlsx"

        return ToolResult(
            name="read",
            status="error",
            output=(
                f"{message}\nSupported file formats: {', '.join(sorted((*_EXTRACTORS, *_IMAGE_SUFFIXES, *_TEXT_SUFFIXES)))}"
                f"\nAlso supported: directories, non-hidden files without an extension, and {', '.join(_TEXT_FILENAMES)}"
            ),
            exit_code=1,
            command=command,
        )

    return _read_file_content(
        path=path, path_str=path_str, display_path=display_path, suffix=suffix, offset=offset, limit=limit, command=command,
    )


def read(call: ToolCall) -> ToolResult:
    """Read one validated file or directory with a zero-based offset and line limit"""
    path_str = call.args["path"]
    path = resolve_path(path=path_str)
    return read_path(
        path=path, path_str=path_str, offset=call.args["offset"], limit=call.args["limit"],
        command=call.command, display_path=str(path),
    )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="read",
        description="Read directories and supported files, including source code, images, DOCX, PPTX, Jupyter notebooks (.ipynb), CSV, TSV, .xlsx/.xlsm Excel workbooks, and PDF. Unknown formats return an error listing supported formats",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute or working-directory-relative file or directory path"},
                "limit": {"type": "integer", "minimum": 1, "description": "Maximum lines to read", "default": 1000},
                "offset": {"type": "integer", "minimum": 0, "description": "Number of lines to skip. Output line numbers start at 1", "default": 0},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="parallel_safe", stream_phase="inline", read_only=True, allowed_roles=frozenset({"implement", "scout", "verify", "merge"})),
        category="files",
        result_kind="file_content",
        nonblank_arguments=("path",),
    ),
    handler=read,
    permission_assessor=assess_permission,
)
