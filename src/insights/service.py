"""Coordinate insights analysis and report generation

Functions:
    generate_insights: Load sessions, analyze their transcript, render HTML, and persist the report
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from apis.agent_adapter import api_insights
from config.i18n import get_lang
from config.logger import logger
from insights.metrics import collect_metrics
from insights.renderer import render_html
from insights.report import write_report
from insights.schema import ANALYSIS_SCHEMA, parse_analysis
from insights.sessions import build_transcript, load_all_sessions
from prompts.insights import build_insights_prompt


async def generate_insights(
    on_progress: Callable[[str], None] | None = None,
) -> dict:
    """Load sessions, request analysis, render HTML, and persist the report"""

    def stage(name: str) -> None:
        """Notify the caller about the current generation stage"""

        if on_progress is not None:
            on_progress(name)

    started_at = time.monotonic()
    stage(name="sessions")
    loaded = await asyncio.to_thread(load_all_sessions)

    if not loaded:
        raise RuntimeError("no sessions to analyze")

    language = get_lang()
    metrics, transcript = await asyncio.gather(
        asyncio.to_thread(collect_metrics, loaded=loaded),
        asyncio.to_thread(build_transcript, loaded=loaded),
    )
    prompt = build_insights_prompt(
        transcript=transcript,
        metrics=metrics,
        language=language,
    )
    stage(name="metrics")
    logger.info(
        f"insights: {metrics['total_sessions']} sessions, "
        f"transcript={len(transcript)} chars, lang={language}"
    )
    stage(name="model")
    analysis = parse_analysis(raw=await api_insights(prompt=prompt, schema=ANALYSIS_SCHEMA))
    stage(name="render")
    html_text = await asyncio.to_thread(
        render_html,
        analysis=analysis,
        metrics=metrics,
        lang=language,
    )
    path = await asyncio.to_thread(write_report, html_text=html_text)
    logger.info(f"insights: report={path} in {time.monotonic() - started_at:.1f}s")
    return {"report_path": path, "metrics": metrics, "analysis": analysis}
