from typing import ClassVar
from functools import lru_cache

from pygments.lexer import using
from pygments.lexers.css import CssLexer
from pygments.lexers.html import HtmlLexer
from pygments.lexers.javascript import JavascriptLexer
from pygments.style import Style as PygmentsStyle
from pygments.token import string_to_tokentype
from rich.syntax import PygmentsSyntaxTheme, Syntax
from rich.text import Text

from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render

EXT_LEXER_MAP = {
    "py": "python",
    "js": "javascript",
    "ts": "typescript",
    "json": "json",
    "yaml": "yaml",
    "yml": "yaml",
    "toml": "toml",
    "xml": "xml",
    "html": "html",
    "htm": "html",
    "css": "css",
    "sh": "bash",
    "bash": "bash",
    "rs": "rust",
    "go": "go",
    "rb": "ruby",
    "cpp": "cpp",
    "c": "c",
    "h": "c",
    "hpp": "cpp",
    "java": "java",
    "kt": "kotlin",
    "sql": "sql",
    "md": "markdown",
    "conf": "ini",
    "cfg": "ini",
    "ini": "ini",
    "env": "bash",
    "dockerfile": "docker",
    "tsx": "typescript",
    "jsx": "javascript",
    "vue": "vue",
    "svelte": "html",
    "scss": "scss",
    "less": "less",
    "lua": "lua",
    "php": "php",
    "swift": "swift",
    "r": "r",
    "pl": "perl",
    "tf": "terraform",
    "hcl": "terraform",
    "zig": "zig",
    "nim": "nim",
    "dart": "dart",
}


class HtmlContextLexer(HtmlLexer):
    """Keep embedded language context when an HTML preview ends before its closing tag"""

    tokens: ClassVar = {
        "script-content": [
            *HtmlLexer.tokens["script-content"][:2],
            (HtmlLexer.tokens["script-content"][-1][0], using(JavascriptLexer)),
        ],
        "style-content": [
            *HtmlLexer.tokens["style-content"][:2],
            (HtmlLexer.tokens["style-content"][-1][0], using(CssLexer)),
        ],
    }


@lru_cache(maxsize=24)
def _syntax_theme_for(colors: tuple) -> PygmentsSyntaxTheme:
    """Reuse a Pygments style while its effective theme values are unchanged."""
    background, highlight, tokens = colors
    style = type(
        "ConfiguredStyle",
        (PygmentsStyle,),
        {
            "background_color": background,
            "highlight_color": highlight,
            "styles": {string_to_tokentype(s=token): value for token, value in tokens},
        },
    )
    return PygmentsSyntaxTheme(theme=style)


def syntax_theme() -> PygmentsSyntaxTheme:
    """Resolve the current theme without rebuilding identical Pygments styles."""
    configuration = ui_for_render().get(path="syntax")
    signature = (
        configuration["background"],
        configuration["highlight"],
        tuple(sorted(configuration["tokens"].items())),
    )
    return _syntax_theme_for(signature)


def highlight_lines(*, lines: list[str], lexer: str, prefix: str = "", suffix: str = "") -> list[Text]:
    """Highlight source with preceding context and preserve its display rows"""
    code = prefix + "\n".join(lines) + suffix
    selected_lexer = lexer

    if lexer == "html":
        selected_lexer = HtmlContextLexer()

    rendered = Syntax(
        code=code,
        lexer=selected_lexer,
        theme=syntax_theme(),
        line_numbers=False,
        padding=tuple(ui_for_render().get(path="paddings.code")),
        background_color="default",
        word_wrap=False,
    ).highlight(code=code)
    return list(rendered[len(prefix):].split(separator="\n", allow_blank=True))[:len(lines)]
