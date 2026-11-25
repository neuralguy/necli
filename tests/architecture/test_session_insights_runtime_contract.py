from __future__ import annotations


def test_render_html_uses_supplied_localizer_for_title():
    """Render the report title using the supplied localizer"""
    from necli.interfaces.shared.insights.renderer import render_html

    seen = []

    def localize(*, key, **kwargs):
        """Record requested keys and translate the report title"""
        seen.append(key)

        if key == "insights.title":
            return "Localized report title"

        return key

    html = render_html(analysis={}, metrics={}, lang="en", localize=localize)
    assert "insights.title" in seen
    assert "Localized report title" in html
