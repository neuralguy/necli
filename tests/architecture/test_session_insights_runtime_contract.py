from __future__ import annotations


def test_insights_renderer_localizes_generated_html():
    from necli.interfaces.shared.insights.renderer import render_html

    seen = []

    def localize(*, key, **kwargs):
        seen.append(key)
        return key

    html = render_html(analysis={}, metrics={}, lang="en", localize=localize)
    assert "insights.title" in seen
    assert "insights.title" in html
