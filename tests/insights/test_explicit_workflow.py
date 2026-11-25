import asyncio
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from necli.application.insights.metrics import collect_metrics
from necli.application.insights.service import generate_insights
from necli.core.models.session import Message
from necli.infrastructure.persistence.insights_report import list_reports, write_report
from necli.interfaces.shared.insights.renderer import render_html
from necli.resources.prompts.insights import build_insights_prompt


class Sessions:
    """Supply deterministic persisted sessions"""

    def list_sessions(self, *, limit):
        """Return metadata without global persistence"""
        assert limit == 0
        return [{"id": "session", "title": "sample"}]

    def load(self, *, session_id):
        """Return an empty persisted conversation"""
        assert session_id == "session"
        return SimpleNamespace(messages=[])


def test_insights_uses_explicit_collaborators():
    """Forward explicit language, schema, analysis and report output"""
    calls = []
    stages = []

    async def analyze(*, prompt, schema):
        """Record the model instruction and return an analysis object"""
        calls.append((prompt, schema))
        return '{"overview": "sample"}'

    def render(*, analysis, metrics, lang):
        """Validate rendering inputs"""
        assert analysis == {"overview": "sample"}
        assert metrics["total_sessions"] == 1
        assert lang == "en"
        return "report"

    def write(*, html_text):
        """Validate output and return a report identifier"""
        assert html_text == "report"
        return "owned-report"

    result = asyncio.run(
        generate_insights(
            sessions=Sessions(),
            build_prompt=build_insights_prompt,
            analyze=analyze,
            render=render,
            write=write,
            language="en",
            on_progress=stages.append,
        )
    )
    assert result["report_path"] == "owned-report"
    assert result["analysis"] == {"overview": "sample"}
    assert calls[0][1]["type"] == "object"
    assert "SESSION session" in calls[0][0]
    assert stages == ["sessions", "metrics", "model", "render"]


def test_report_directory_is_explicit(tmp_path):
    """Persist and discover reports only within the supplied directory"""
    directory = tmp_path / "reports"
    assert list_reports(report_directory=directory) == []
    path = write_report(html_text="report", report_directory=directory)
    assert path.read_text(encoding="utf-8") == "report"
    assert list_reports(report_directory=directory) == [path]


def test_renderer_uses_injected_localization():
    """Render standalone HTML using the explicitly supplied translator"""
    keys = []

    def localize(*, key, **kwargs):
        """Record every requested report label"""
        keys.append(key)
        return key

    metrics = collect_metrics(
        loaded=[{"meta": {"id": "session"}, "session": SimpleNamespace(messages=[])}]
    )
    report = render_html(analysis={}, metrics=metrics, lang="en", localize=localize)
    assert "insights.title" in keys
    assert "insights.title" in report
    assert "<html" in report


def test_dashboard_metrics_use_archived_calls_and_preserve_missing_metadata():
    """Aggregate UTC activity and native calls without inventing missing token totals"""
    metrics = collect_metrics(loaded=[{
        "meta": {"id": "first", "working_dir": "/work", "models": ["model"],
                 "input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 40},
        "session": SimpleNamespace(messages=[
            Message(role="user", content="task", timestamp=1792020600),
            Message(role="assistant", content="done", timestamp=1792024200,
                    usage={"input": 80, "output": 10}, model="model", duration=2),
            Message(role="tool_call", content="", timestamp=1792024200,
                    tool_calls=[{"name": "subagent"}, {"name": "read"}]),
        ]),
    }, {"meta": {"id": "empty"}, "session": SimpleNamespace(messages=[])}])
    assert metrics["total_tool_calls"] == 2
    assert metrics["delegation_sessions"] == 1
    assert metrics["models"] == [("model", 1)]
    assert sum(row[1] for row in metrics["daily"]) == 1
    assert sum(row[3] for row in metrics["daily"]) == 90
    assert metrics["session_metrics"]["input_tokens"] == [1, 60, 60, 60, 60, 60]
    assert metrics["session_metrics"]["duration"] == [1, 2, 2, 2, 2, 2]
    assert metrics["distribution"] == [1, 1, 0, 0, 0]
    assert metrics["subagent_coverage"] == 0
    assert metrics["directories"][0] == ["/work", 1, 1, 120, 1]


def test_dashboard_escapes_embedded_script_data():
    """Keep persisted names from terminating the inline report script"""
    report = render_html(
        analysis={}, metrics={"models": [["</script><script>alert(1)</script>", 1]]},
        lang="en", localize=lambda **kwargs: kwargs["key"],
    )
    assert "https://fonts.googleapis.com" not in report
    assert "<script>alert(1)</script>" not in report
    assert "\\u003c/script>" in report
    assert 'data-theme="dark"' in report


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_dashboard_runs_in_browser(tmp_path, lang):
    """Exercise generated HTML, date filters, model search, theme and CSV in Chromium"""
    browser = shutil.which(cmd="chromium")

    if browser is None:
        pytest.skip(reason="Chromium is unavailable")

    metrics = collect_metrics(loaded=[{
        "meta": {"id": "session", "working_dir": "<work>", "models": ["safe<model>"],
                 "input_tokens": 100, "output_tokens": 20},
        "session": SimpleNamespace(messages=[
            Message(role="user", content="task", timestamp=1792020600),
            Message(role="assistant", content="done", timestamp=1792193400,
                    usage={"input": 100, "output": 20}),
        ]),
    }])
    report = render_html(analysis={}, metrics=metrics, lang=lang,
                         localize=lambda **kwargs: kwargs["key"])
    checks = """
<script>
try {
  if (document.querySelectorAll('.day').length !== 3) throw Error('missing zero day');
  document.getElementById('theme').click();
  if (document.documentElement.dataset.theme !== 'light') throw Error('theme');
  document.getElementById('model-search').value = 'absent';
  document.getElementById('model-search').dispatchEvent(new Event('input'));
  if (document.querySelector('#model-chart .fill')) throw Error('search');
  document.getElementById('model-search').value = 'safe';
  document.getElementById('model-search').dispatchEvent(new Event('input'));
  if (!document.getElementById('model-chart').textContent.includes('safe<model>')) throw Error('escaping');
  document.getElementById('date-from').value = document.getElementById('date-to').value;
  document.getElementById('period').dispatchEvent(new Event('submit', {cancelable:true}));
  if (document.querySelectorAll('.day').length !== 1) throw Error('period');
  document.getElementById('date-from').value = '2099-01-01';
  document.getElementById('period').dispatchEvent(new Event('submit', {cancelable:true}));
  if (document.getElementById('period-error').hidden) throw Error('invalid period');
  if (document.querySelectorAll('.day').length !== 1) throw Error('invalid changed chart');
  document.getElementById('reset-period').click();
  if (document.querySelectorAll('.day').length !== 3) throw Error('reset');
  document.querySelector('.day').dispatchEvent(new KeyboardEvent('keydown', {key:'End',bubbles:true}));
  if (document.querySelectorAll('.day')[2].getAttribute('aria-pressed') !== 'true') throw Error('keyboard');
  let exported = false;
  URL.createObjectURL = blob => { exported = blob.size > 0; return 'blob:test'; };
  HTMLAnchorElement.prototype.click = function () {};
  document.getElementById('export-csv').click();
  if (!exported) throw Error('CSV');
  document.body.dataset.check = 'passed';
} catch (error) {
  document.body.dataset.check = error.message;
}
</script>
"""
    path = tmp_path / "report.html"
    path.write_text(data=report.replace("</body>", checks + "</body>"), encoding="utf-8")
    result = subprocess.run(
        args=[browser, "--headless", "--no-sandbox", "--disable-gpu",
              "--dump-dom", path.as_uri()], capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert 'data-check="passed"' in result.stdout, result.stdout[-3000:]
    assert '<work>' not in result.stdout
