from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from necli.application.insights.metrics import collect_metrics
from necli.application.insights.schema import ANALYSIS_SCHEMA, parse_analysis
from necli.application.insights.sessions import build_transcript, load_all_sessions
from necli.application.sessions.service import SessionService


async def generate_insights(
    *,
    sessions: SessionService,
    build_prompt: Callable[..., str],
    analyze: Callable[..., Awaitable[str]],
    render: Callable[..., str],
    write: Callable[..., object],
    language: str,
    on_progress: Callable[[str], None] | None = None,
) -> dict:
    """Analyze persisted sessions and emit the report through explicit collaborators"""

    def stage(name: str) -> None:
        """Notify the caller about the current generation stage"""
        if on_progress is not None:
            on_progress(name)

    stage(name="sessions")
    loaded = await asyncio.to_thread(load_all_sessions, sessions=sessions)

    if not loaded:
        raise RuntimeError("no sessions to analyze")

    metrics, transcript = await asyncio.gather(
        asyncio.to_thread(collect_metrics, loaded=loaded),
        asyncio.to_thread(build_transcript, loaded=loaded),
    )
    prompt = build_prompt(transcript=transcript, metrics=metrics, language=language)
    stage(name="metrics")
    stage(name="model")
    analysis = parse_analysis(raw=await analyze(prompt=prompt, schema=ANALYSIS_SCHEMA))
    stage(name="render")
    html_text = await asyncio.to_thread(render, analysis=analysis, metrics=metrics, lang=language)
    path = await asyncio.to_thread(write, html_text=html_text)
    return {"report_path": path, "metrics": metrics, "analysis": analysis}
