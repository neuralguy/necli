from __future__ import annotations

import datetime
from pathlib import Path


def list_reports(*, report_directory: Path) -> list[Path]:
    """List persisted HTML reports from newest to oldest"""

    if not report_directory.exists():
        return []

    return sorted(report_directory.glob("report-*.html"), reverse=True)


def write_report(*, html_text: str, report_directory: Path) -> Path:
    """Persist a rendered report in the insights directory"""
    report_directory.mkdir(parents=True, exist_ok=True)
    path = report_directory / (f"report-{datetime.datetime.now().strftime('%Y-%m-%d-%H%M%S')}.html")
    path.write_text(data=html_text, encoding="utf-8")
    return path
