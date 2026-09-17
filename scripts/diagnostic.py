#!/usr/bin/env python3
"""Run repository-specific checks and language-server diagnostics from the command line

Constants:
    PROJECT_ROOT - Locates the repository whose files are checked

Functions:
    _repository_findings - Runs repository rules supported for the target file type
    _lsp_rows - Extracts result rows and an availability note from an LSP result
    _format_finding - Formats one repository-rule finding for terminal output
    _display_path - Returns a project-relative path when possible
    diagnose_path - Runs all available checks for one file
    main - Parses command-line paths and reports findings
"""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

lsp_client = importlib.import_module("apis.lsp_client")
rules = importlib.import_module("diagnostic_rules")
runtime_models = importlib.import_module("tools.runtime.models")


def _repository_findings(*, path: Path, project_root: Path) -> list[Any]:
    """Run repository rules supported for the target file type"""
    suffix = path.suffix.casefold()

    if suffix == ".py":
        return rules.analyze_python_file(path=path, project_root=project_root)

    if suffix in {".md", ".rst", ".txt"}:
        return rules.analyze_documentation_file(path=path)

    return []


def _lsp_rows(*, result: Any) -> tuple[list[str], str]:
    """Extract result rows and an availability note from an LSP result"""

    if result.status == "error":
        note = (result.output or "LSP unavailable").replace("\n", " ").strip()
        return [], f"LSP unavailable: {note}"

    output = (result.output or "").strip()

    if not output or output == "Всё корректно ✓":
        return [], ""

    lines = output.splitlines()

    if len(lines) <= 1:
        return lines, ""

    return [line for line in lines[1:] if line.strip()], ""


def _format_finding(*, finding: Any) -> str:
    """Format one repository-rule finding for terminal output"""
    severity = finding.severity.value.upper()
    return f"  {severity} {finding.line}:{finding.column} [{finding.rule}] {finding.message}"


def _display_path(*, path: Path, project_root: Path) -> str:
    """Return a project-relative path when possible"""

    try:
        return path.resolve().relative_to(project_root).as_posix()
    except ValueError:
        return str(path)


def diagnose_path(*, path: Path, project_root: Path) -> tuple[str, bool]:
    """Run all available checks for one file"""
    findings = _repository_findings(path=path, project_root=project_root)
    result = lsp_client.execute_lsp_diagnostics(
        call=runtime_models.ToolCall(
            command="language_server_check",
            tool_name="language_server_check",
            args={"path": str(path)},
        )
    )
    lsp_rows, lsp_note = _lsp_rows(result=result)
    rows = [*lsp_rows, *(_format_finding(finding=finding) for finding in findings)]
    header = f"{_display_path(path=path, project_root=project_root)}: {len(rows)} findings"

    if lsp_note:
        header = f"{header} · {lsp_note}"

    return "\n".join([header, *rows]), bool(rows)


def main() -> int:
    """Parse command-line paths and report findings"""
    parser = argparse.ArgumentParser(description="Run repository and LSP checks for files")
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    failed = False

    for raw_path in args.paths:
        path = raw_path.resolve()

        if not path.is_file():
            print(f"File not found: {raw_path}", file=sys.stderr)
            failed = True
            continue

        output, has_findings = diagnose_path(path=path, project_root=PROJECT_ROOT)
        print(output)
        failed = failed or has_findings

    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
