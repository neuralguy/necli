"""Persist rendered insights reports

Functions:
    list_reports: Lists persisted HTML reports from newest to oldest
    write_report: Writes rendered HTML to a timestamped report in the insights directory
"""

from __future__ import annotations

import datetime
from pathlib import Path

from config.paths import BASE_DIR


def list_reports() -> list[Path]:
    """List persisted HTML reports from newest to oldest"""
    report_directory = BASE_DIR / "insights"

    if not report_directory.exists():
        return []

    return sorted(report_directory.glob("report-*.html"), reverse=True)


def write_report(html_text: str) -> Path:
    """Persist a rendered report in the insights directory"""
    report_directory = BASE_DIR / "insights"
    report_directory.mkdir(parents=True, exist_ok=True)
    path = report_directory / (f"report-{datetime.datetime.now().strftime('%Y-%m-%d-%H%M%S')}.html")
    path.write_text(data=html_text, encoding="utf-8")
    return path
