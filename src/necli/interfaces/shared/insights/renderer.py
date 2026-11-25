from __future__ import annotations

import datetime
import html
import json
from collections.abc import Callable
from pathlib import Path
from string import Template


def _esc(value, /) -> str:
    """Escape a value for safe HTML interpolation"""
    return html.escape(s=str(value))


def _bars(pairs, color: str) -> str:
    """Render labeled values as proportional HTML bars"""
    normalized_pairs = []

    for label, count in pairs:
        normalized_label = str(label)

        if normalized_label.strip():
            normalized_pairs.append((normalized_label, int(count)))

    if not normalized_pairs:
        return '<p class="empty">—</p>'

    maximum = max(count for _, count in normalized_pairs) or 1
    rows = []

    for label, count in normalized_pairs:
        rows.append(
            f'<div class="bar-row"><div class="bar-label">{_esc(label)}</div>'
            f'<div class="bar-track"><div class="bar-fill" '
            f'style="width:{count / maximum * 100:.1f}%;background:{color}"></div></div>'
            f'<div class="bar-value">{count}</div></div>'
        )

    return "".join(rows)


def render_html(*, analysis: dict, metrics: dict, lang: str, localize: Callable[..., str]) -> str:
    """Render analysis and metrics through the standalone report template"""

    def translate(key: str, /, **kwargs) -> str:
        """Read a localized report string"""
        return localize(key=f"insights.{key}", **kwargs)

    def localize_metric(value, /):
        """Localize a technical metric label"""
        translation_keys = {
            "Morning (6-12)": "tod.morning",
            "Afternoon (12-18)": "tod.afternoon",
            "Evening (18-24)": "tod.evening",
            "Night (0-6)": "tod.night",
            "Traceback": "err.traceback",
            "Command/File not found": "err.cmd_not_found",
            "Permission denied": "err.permission",
            "Not found": "err.not_found",
            "Other error": "err.other",
        }
        normalized_value = str(value)

        if normalized_value in translation_keys:
            return translate(translation_keys[normalized_value])

        return value

    copy_label = translate("copy")
    copy_all_label = translate("copy_all")
    paste_label = translate("paste_agent")

    def prompt_block(prompt: str) -> str:
        """Render a copyable prompt when content is present"""

        if not prompt:
            return ""

        return (
            f'<div class="pattern-prompt"><div class="prompt-label">{paste_label}</div>'
            f"<code>{_esc(prompt)}</code>"
            f'<button class="copy-btn" onclick="copyText(this)">{copy_label}</button></div>'
        )

    span = ""

    if metrics.get("first_ts") and metrics.get("last_ts"):
        span = (
            f"{datetime.datetime.fromtimestamp(timestamp=metrics['first_ts'], tz=datetime.timezone.utc).strftime('%Y-%m-%d')} → "
            f"{datetime.datetime.fromtimestamp(timestamp=metrics['last_ts'], tz=datetime.timezone.utc).strftime('%Y-%m-%d')}"
        )

    glance = analysis.get("glance") or {}
    glance_html = ""

    for key, label in (
        ("working", translate("glance.working")),
        ("hindering", translate("glance.hindering")),
        ("quick_wins", translate("glance.quick_wins")),
        ("ambitious", translate("glance.ambitious")),
    ):
        if glance.get(key):
            glance_html += (
                f'<div class="glance-section"><strong>{label}:</strong> {_esc(glance[key])}</div>'
            )

    if not glance_html:
        glance_html = '<p class="empty">—</p>'

    areas_html = (
        "".join(
            f'<div class="project-area"><div class="area-header">'
            f'<span class="area-name">{_esc(item.get("name", ""))}</span>'
            f'<span class="area-count">{_esc(item.get("sessions", ""))}</span></div>'
            f'<div class="area-desc">{_esc(item.get("desc", ""))}</div></div>'
            for item in (analysis.get("project_areas") or [])
            if isinstance(item, dict)
        )
        or '<p class="empty">—</p>'
    )
    wins_html = (
        "".join(
            f'<div class="big-win"><div class="big-win-title">'
            f"{_esc(item.get('title', ''))}</div>"
            f'<div class="big-win-desc">{_esc(item.get("desc", ""))}</div></div>'
            for item in (analysis.get("big_wins") or [])
            if isinstance(item, dict)
        )
        or '<p class="empty">—</p>'
    )
    friction_html = ""

    for item in analysis.get("friction") or []:
        if not isinstance(item, dict):
            continue

        examples = []

        for example in item.get("examples") or []:
            normalized_example = str(example)

            if normalized_example.strip():
                examples.append(f"<li>{_esc(normalized_example)}</li>")

        examples_html = "".join(examples)
        examples_block = ""

        if examples_html:
            examples_block = f'<ul class="friction-examples">{examples_html}</ul>'

        friction_html += (
            f'<div class="friction-category"><div class="friction-title">'
            f"{_esc(item.get('title', ''))}</div>"
            f'<div class="friction-desc">{_esc(item.get("desc", ""))}</div>'
            f"{examples_block}</div>"
        )

    friction_html = friction_html or '<p class="empty">—</p>'
    features_html = ""

    for item in analysis.get("features_to_try") or []:
        if not isinstance(item, dict):
            continue

        example_block = ""
        example = item.get("example", "")

        if example:
            example_block = (
                f'<div class="feature-code"><code>{_esc(example)}</code>'
                f'<button class="copy-btn" onclick="copyText(this)">{copy_label}</button></div>'
            )

        features_html += (
            f'<div class="feature-card"><div class="feature-title">'
            f"{_esc(item.get('title', ''))}</div>"
            f'<div class="feature-oneliner">{_esc(item.get("oneliner", ""))}</div>'
            f'<div class="feature-why"><strong>{translate("why_you")}</strong> '
            f"{_esc(item.get('why', ''))}</div>{example_block}</div>"
        )

    features_html = features_html or '<p class="empty">—</p>'
    patterns_html = ""

    for item in analysis.get("usage_patterns") or []:
        if not isinstance(item, dict):
            continue

        patterns_html += (
            f'<div class="pattern-card"><div class="pattern-title">'
            f"{_esc(item.get('title', ''))}</div>"
            f'<div class="pattern-summary">{_esc(item.get("summary", ""))}</div>'
            f'<div class="pattern-detail">{_esc(item.get("detail", ""))}</div>'
            f"{prompt_block(prompt=item.get('prompt', ''))}</div>"
        )

    patterns_html = patterns_html or '<p class="empty">—</p>'
    horizon_html = ""

    for item in analysis.get("horizon") or []:
        if not isinstance(item, dict):
            continue

        tip = ""

        if item.get("tip"):
            tip = (
                f'<div class="horizon-tip"><strong>{translate("getting_started")}</strong> '
                f"{_esc(item.get('tip', ''))}</div>"
            )

        horizon_html += (
            f'<div class="horizon-card"><div class="horizon-title">'
            f"{_esc(item.get('title', ''))}</div>"
            f'<div class="horizon-possible">{_esc(item.get("possible", ""))}</div>'
            f"{tip}{prompt_block(prompt=item.get('prompt', ''))}</div>"
        )

    horizon_html = horizon_html or '<p class="empty">—</p>'
    agents_items = ""

    for index, item in enumerate(analysis.get("agents_md") or []):
        if not isinstance(item, dict):
            continue

        text = item.get("text", "")
        why = ""

        if item.get("why"):
            why = f'<div class="cmd-why">{_esc(item.get("why", ""))}</div>'

        agents_items += (
            f'<div class="agent-rule-item">'
            f'<input type="checkbox" id="cmd-{index}" class="cmd-checkbox" checked '
            f'data-text="{_esc(text)}"><label for="cmd-{index}">'
            f'<code class="cmd-code">{_esc(text)}</code>'
            f'<button class="copy-btn" onclick="copyCmdItem({index})">{copy_label}</button>'
            f"</label>{why}</div>"
        )

    agents_items = agents_items or '<p class="empty">—</p>'
    fun = analysis.get("fun_ending") or {}
    fun_html = ""

    if fun.get("headline"):
        fun_html = (
            f'<div class="fun-ending"><div class="fun-headline">'
            f'"{_esc(fun.get("headline"))}"</div>'
            f'<div class="fun-detail">{_esc(fun.get("detail", ""))}</div></div>'
        )

    intents_bars = _bars(
        pairs=[
            (item.get("label"), item.get("count"))
            for item in (analysis.get("intents") or [])
            if isinstance(item, dict)
        ],
        color="#2563eb",
    )
    session_bars = _bars(
        pairs=[
            (item.get("label"), item.get("count"))
            for item in (analysis.get("session_types") or [])
            if isinstance(item, dict)
        ],
        color="#8b5cf6",
    )
    satisfaction_bars = _bars(
        pairs=[
            (item.get("label"), item.get("count"))
            for item in (analysis.get("satisfaction") or [])
            if isinstance(item, dict)
        ],
        color="#eab308",
    )
    tools_bars = _bars(pairs=metrics.get("top_tools", []), color="#0891b2")
    error_bars = _bars(
        pairs=[(localize_metric(label), count) for label, count in metrics.get("error_kinds", [])],
        color="#dc2626",
    )
    time_of_day_bars = _bars(
        pairs=[(localize_metric(label), count) for label, count in metrics.get("time_of_day", [])],
        color="#8b5cf6",
    )
    static_directory = Path(__file__).with_name("static")
    dashboard_data = json.dumps(obj=metrics, ensure_ascii=False).replace("<", "\\u003c")
    script = Template(
        template=(static_directory / "report.js").read_text(encoding="utf-8")
    ).substitute(
        {
            "report_data": dashboard_data,
            "js_copy": json.dumps(obj=copy_label),
            "js_copied": json.dumps(obj=translate("copied")),
            "js_copied_n": json.dumps(obj=translate("copied_n")),
            "js_copy_all": json.dumps(obj=copy_all_label),
        }
    )
    return Template(
        template=(Path(__file__).with_name("templates") / "report.html").read_text(encoding="utf-8")
    ).substitute(
        {
            "active_days": metrics.get("active_days", 0),
            "agents_hint": translate("agents.hint"),
            "agents_items": agents_items,
            "areas_html": areas_html,
            "avg_session_size": metrics.get("avg_session_size", 0),
            "chart_errors": translate("chart.errors"),
            "chart_intents": translate("chart.intents"),
            "chart_overlap": translate("chart.overlap"),
            "chart_satisfaction": translate("chart.satisfaction"),
            "chart_session_types": translate("chart.session_types"),
            "chart_time_of_day": translate("chart.tod"),
            "chart_tools": translate("chart.tools"),
            "copy_all": copy_all_label,
            "error_bars": error_bars,
            "features_html": features_html,
            "friction_html": friction_html,
            "fun_html": fun_html,
            "glance_html": glance_html,
            "glance_title": translate("glance.title"),
            "horizon_html": horizon_html,
            "intents_bars": intents_bars,
            "lang": html.escape(s=lang),
            "msgs_per_day": metrics.get("msgs_per_day", 0),
            "overlap_text": translate(
                "overlap.text",
                n=metrics.get("overlap_events", 0),
            ),
            "patterns_html": patterns_html,
            "satisfaction_bars": satisfaction_bars,
            "script": script,
            "section_agents": translate("section.agents"),
            "section_features": translate("section.features"),
            "section_friction": translate("section.friction"),
            "section_horizon": translate("section.horizon"),
            "section_patterns": translate("section.patterns"),
            "section_usage": translate("section.usage"),
            "section_wins": translate("section.wins"),
            "section_work": translate("section.work"),
            "session_bars": session_bars,
            "stat_active_days": translate("stat.active_days"),
            "stat_messages": translate("stat.messages"),
            "stat_msgs_per_day": translate("stat.msgs_per_day"),
            "stat_msgs_per_session": translate("stat.msgs_per_session"),
            "stat_sessions": translate("stat.sessions"),
            "stat_tool_calls": translate("stat.tool_calls"),
            "styles": (static_directory / "report.css").read_text(encoding="utf-8"),
            "subtitle": translate(
                "report.subtitle",
                messages=metrics.get("total_user", 0),
                sessions=metrics.get("total_sessions", 0),
                span=span,
                time=datetime.datetime.now(tz=datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            ),
            "time_of_day_bars": time_of_day_bars,
            "title": localize(key="insights.title"),
            "tools_bars": tools_bars,
            "total_sessions": metrics.get("total_sessions", 0),
            "total_tool_calls": metrics.get("total_tool_calls", 0),
            "total_user": metrics.get("total_user", 0),
            "wins_html": wins_html,
        }
    )
