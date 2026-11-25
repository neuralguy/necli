import xml.etree.ElementTree as ET

import pytest

from necli.infrastructure.documents.docx.mathml import LatexError, latex_to_omml, omml_to_mathml


def convert(*, latex):
    """Convert LaTeX through Office Math to MathML"""
    omml = latex_to_omml(latex=latex)
    mathml = omml_to_mathml(omml_xml=omml)
    return omml, mathml


def test_right_command_boundary_and_delimiters():
    """Keep arrow commands inside paired delimiters and honor empty ends"""
    _, result = convert(latex=r"\left. x \rightarrow y \right|")
    assert "→" in result
    assert "(</mo>" not in result
    assert "|</mo>" in result
    _, result = convert(latex=r"\left( x \rightleftharpoons y \right)")
    assert "⇌" in result
    _, result = convert(latex=r"\begin{cases}x & y\end{cases}")
    assert "{</mo>" in result
    assert ")</mo>" not in result
    for latex in (r"\left< x \right>", r"\left\lbrace x \right\rbrace", r"\left\vert x \right\vert"):
        convert(latex=latex)


def test_styles_numbers_and_sum():
    """Style every run without duplicate properties and attach numeric bases"""
    omml, _ = convert(latex=r"\mathbf{\frac{\text{x}}{y^2}}")
    root = ET.fromstring(text=f'<root xmlns:m="urn:m" xmlns:w="urn:w">{omml}</root>')
    runs = root.findall(path=".//{urn:m}r")
    assert len(runs) == 3
    for run in runs:
        properties = run.findall(path="{urn:m}rPr")
        assert len(properties) == 1
        assert properties[0].find(path="{urn:m}sty").get("{urn:m}val") == "b"
    omml, result = convert(latex="12^2")
    assert "<m:e><m:r>" in omml
    assert "<mn>12</mn>" in result
    omml, _ = convert(latex=r"\sum_{i=0} x")
    assert "<m:e><m:r>" in omml
    assert omml.endswith("</m:e></m:nary>")


def test_text_commands_and_backslash():
    """Distinguish math commands from text escapes"""
    omml, result = convert(latex=r"\mathrm{\alpha} + \text{a\}b \& c} + \backslash")
    assert "α" in result
    assert "a}b &amp; c" in result
    assert "\\</m:t>" in omml
    assert "∖" not in omml


def test_spacing_and_braces_roundtrip():
    """Preserve signed spacing and brace positions in MathML"""
    _, result = convert(latex=r"a\!b\quad c\qquad d")
    assert 'width="-0.166667em"' in result
    assert 'width="1em"' in result
    assert 'width="2em"' in result
    _, result = convert(latex=r"\underbrace{x}+\overbrace{y}")
    assert "<munder>" in result and "⏟" in result
    assert "<mover>" in result and "⏞" in result


def test_malformed_fragments_fail():
    """Reject truncated XML and unfinished LaTeX"""
    with pytest.raises(ValueError):
        omml_to_mathml(omml_xml="<m:oMath><m:r><m:t>x</m:t>")
    with pytest.raises(ValueError):
        omml_to_mathml(omml_xml="<m:oMath></m:oMath><m:oMath\n>")
    with pytest.raises(LatexError):
        latex_to_omml(latex="x\\")
