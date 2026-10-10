try:
    from pylatexenc.latex2text import LatexNodes2Text
except ImportError:
    LatexNodes2Text = None


def convert_latex_fragment(fragment: str) -> str:
    """Convert supported LaTeX markup with the installed third-party parser."""
    if LatexNodes2Text is None:
        raise RuntimeError("LaTeX rendering requires pylatexenc")
    return LatexNodes2Text().latex_to_text(fragment)
