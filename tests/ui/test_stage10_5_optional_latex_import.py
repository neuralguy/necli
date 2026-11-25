import pytest

from necli.interfaces.cli.ui import formatting


def test_numeric_and_plain_text_output_do_not_require_latex_parser():
    assert formatting.format_tokens(1500) == "1.5K"
    assert formatting.latex_to_unicode("normal text without math") == "normal text without math"


def test_math_rendering_reports_missing_optional_dependency():
    with pytest.raises(RuntimeError, match="requires pylatexenc"):
        formatting.latex_to_unicode("\\(x^2\\)")


def test_math_uses_run_supplied_converter_without_importing_parser():
    fragments = []

    def convert(fragment):
        fragments.append(fragment)
        return "X"

    assert formatting.latex_to_unicode("A \\(x^2\\) B", convert_fragment=convert) == "A X B"
    assert fragments == ["x^2"]
