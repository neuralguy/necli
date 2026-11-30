import re
from functools import lru_cache
from itertools import zip_longest
from unicodedata import normalize

from pylatexenc.latex2text import (
    EnvironmentTextSpec,
    LatexNodes2Text,
    MacroTextSpec,
    SpecialsTextSpec,
)
from pylatexenc.latex2text import (
    get_default_latex_context_db as text_context,
)
from pylatexenc.latexwalker import (
    LatexMacroNode,
    LatexSpecialsNode,
    LatexWalker,
    LatexWalkerParseError,
)
from pylatexenc.latexwalker import get_default_latex_context_db as syntax_context
from pylatexenc.macrospec import MacroSpec, MacroStandardArgsParser, SpecialsSpec
from wcwidth import wcswidth

_MATRIX_DELIMITERS = {
    "matrix": ("", ""), "smallmatrix": ("", ""), "array": ("", ""),
    "pmatrix": ("(⎛⎜⎝", ")⎞⎟⎠"), "psmallmatrix": ("(⎛⎜⎝", ")⎞⎟⎠"),
    "bmatrix": ("[⎡⎢⎣", "]⎤⎥⎦"), "bsmallmatrix": ("[⎡⎢⎣", "]⎤⎥⎦"),
    "Bmatrix": ("{⎧⎪⎩", "}⎫⎪⎭"), "cases": ("{⎧⎪⎩", ""),
    "vmatrix": ("||||", "||||"), "Vmatrix": ("‖‖‖‖", "‖‖‖‖"),
}


_EQUATION_ROWS = ("aligned", "align", "align*", "split", "gathered", "gather", "gather*", "multline", "multline*")


class _UnsupportedMath(ValueError):
    """Signal that a fragment cannot be represented without losing notation"""


class _MathText(LatexNodes2Text):
    """Distinguish source whitespace from line breaks produced by math layout"""

    def chars_node_to_text(self, node, textcol=0):
        """Fold source line breaks without touching matrix rows or explicit breaks"""
        value = super().chars_node_to_text(node=node, textcol=textcol)

        if node.parsing_state.in_math_mode:
            value = value.replace("'", "′")

        # Match source line endings together with surrounding indentation
        return re.sub(pattern=r"[ \t]*(?:\r?\n[ \t]*)+", repl=" ", string=value)


class _ScriptArgumentParser(MacroStandardArgsParser):
    """Read a script token together with the operand of a math alphabet switch"""

    def parse_args(self, w, pos, parsing_state=None):
        """Consume the styled argument without taking the following factor"""
        args, start, length = super().parse_args(w=w, pos=pos, parsing_state=parsing_state)
        token = args.argnlist[0]

        if isinstance(token, LatexMacroNode) and token.macroname in (
            "mathrm", "mathit", "mathbf", "mathsf", "mathtt", "mathcal", "mathbb", "mathfrak", "mathscr",
        ):
            nodes, begin, size = w.get_latex_nodes(pos=token.pos, read_max_nodes=1, parsing_state=parsing_state)
            args.argnlist[0] = nodes[0]
            length = begin + size - start

        return args, start, length


def _keep_source(node):
    """Reject a notation that the terminal converter does not interpret"""
    raise _UnsupportedMath(node.latex_verbatim())


def _script(marker: str, value: str) -> str:
    """Use script glyphs where possible and retain grouping otherwise"""
    if marker == "^":
        source = "0123456789+-=()abcdefghijklmnoprstuvwxyzT𝖳"
        glyphs = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᵀᵀ"
    else:
        source = "0123456789+-=()aeioxhjklmnpst"
        glyphs = "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑᵢₒₓₕⱼₖₗₘₙₚₛₜ"

    if value and all(char in source for char in value):
        return value.translate(str.maketrans(source, glyphs))

    return f"{marker}{{{value}}}"


def _script_text(node, l2tobj) -> str:
    """Convert nested notation before positioning an index or exponent"""
    if node.nodeargd is None:
        raise _UnsupportedMath(node.latex_verbatim())

    arg = node.nodeargd.argnlist[0]

    if isinstance(arg, LatexMacroNode) and arg.nodeargd is None:
        spec = arg.parsing_state.latex_context.get_macro_spec(macroname=arg.macroname)

        if spec is not None and spec.args_parser.argspec:
            raise _UnsupportedMath(node.latex_verbatim())

    return _script(marker=node.specials_chars, value=l2tobj.node_arg_to_text(node=node, k=0))


def _fraction(node, l2tobj) -> str:
    """Group composite operands so linear fractions preserve their meaning"""
    operands = []

    for index in range(2):
        value = l2tobj.node_arg_to_text(node=node, k=index).strip()

        if not value.isalnum() or (index == 1 and len(value) > 1 and not value.isdecimal()):
            value = f"({value})"

        operands.append(value)

    fraction = "/".join(operands)
    after = node.parsing_state.s[node.pos + node.len:].lstrip()

    if after and (after[0].isalnum() or after[0] in "^_{("):
        return f"({fraction})"

    return fraction


def _root(node, l2tobj) -> str:
    """Preserve the degree of a radical as well as its radicand"""
    degree = l2tobj.node_arg_to_text(node=node, k=0)
    root = {"": "√", "2": "√", "3": "∛", "4": "∜"}.get(degree)

    if root is None:
        root = _script(marker="^", value=degree) + "√"

    return f"{root}({l2tobj.node_arg_to_text(node=node, k=1)})"


def _annotation(node, l2tobj) -> str:
    """Attach upper and lower annotations to an explicit base"""
    base = l2tobj.node_arg_to_text(node=node, k=1)
    marker = "^"

    if node.macroname == "underset":
        marker = "_"

    if len(base) > 1 and not base.isalnum():
        base = f"({base})"

    return base + _script(marker=marker, value=l2tobj.node_arg_to_text(node=node, k=0))


def _accent(node, l2tobj) -> str:
    """Apply a visible combining mark across the annotated argument"""
    mark = _ACCENTS[node.macroname]
    return normalize("NFC", "".join(char + mark for char in l2tobj.node_arg_to_text(node=node, k=0)))


_ACCENTS = {
    "widehat": "\u0302", "widetilde": "\u0303", "overline": "\u0305", "underline": "\u0332",
    "overrightarrow": "\u20d7", "overleftarrow": "\u20d6", "overleftrightarrow": "\u20e1",
}


def _double_prime_or_quote(node) -> str:
    """Render paired apostrophes as a derivative in math and a closing quote in text"""
    if node.parsing_state.in_math_mode:
        return "″"

    return "”"


def _named_operator(node) -> str:
    """Separate an operator name from a following unparenthesized word or number"""
    after = node.pos + node.len

    if node.parsing_state.s[after:after + 1].isalnum():
        return f"{node.macroname} "

    return node.macroname


def _delimiter(node, l2tobj) -> str:
    """Render a sized delimiter without printing the invisible delimiter dot"""
    value = l2tobj.node_arg_to_text(node=node, k=0)

    if value == ".":
        return ""

    return value


def _matrix_text(node, l2tobj) -> str:
    """Lay out parsed cells by terminal width without splitting nested expressions"""
    rows = []
    row = []
    cell = []

    for child in node.nodelist:
        if isinstance(child, LatexSpecialsNode) and child.specials_chars == "&":
            row.append(l2tobj.nodelist_to_text(nodelist=cell).strip())
            cell = []
        elif isinstance(child, LatexMacroNode) and child.macroname == "\\":
            row.append(l2tobj.nodelist_to_text(nodelist=cell).strip())
            rows.append(row)
            row = []
            cell = []
        else:
            cell.append(child)

    last = l2tobj.nodelist_to_text(nodelist=cell).strip()

    if row or last or not rows:
        rows.append([*row, last])

    lines = []

    for row in rows:
        lines.extend(zip_longest(*(value.splitlines() or [""] for value in row), fillvalue=""))

    widths = [max(map(wcswidth, column)) for column in zip_longest(*lines, fillvalue="")]
    left, right = _MATRIX_DELIMITERS.get(node.environmentname, ("", ""))
    result = []

    for index, cells in enumerate(lines):
        columns = []

        for column, (width, value) in enumerate(zip_longest(widths, cells, fillvalue="")):
            padding = " " * (width - wcswidth(value))

            if node.environmentname in _EQUATION_ROWS and column % 2:
                columns.append(value + padding)
            else:
                columns.append(padding + value)

        body = "  ".join(columns)

        if len(lines) == 1:
            part = 0
        elif index == 0:
            part = 1
        elif index == len(lines) - 1:
            part = 3
        else:
            part = 2

        if left:
            body = left[part] + " " + body

        if right:
            body += " " + right[part]

        result.append(body.rstrip())

    return "\n" + "\n".join(result) + "\n"


@lru_cache(maxsize=1)
def _math_contexts():
    """Build the shared read-only parsing and rendering vocabulary"""
    output = text_context()
    output.set_unknown_macro_spec(macrospec=MacroTextSpec(macroname="", simplify_repl=_keep_source))
    output.set_unknown_environment_spec(environmentspec=EnvironmentTextSpec(environmentname="", simplify_repl=_keep_source))
    commands = {}

    for names, arguments, render in (
        ("frac dfrac tfrac nicefrac textfrac", "{{", _fraction),
        ("sqrt", "[{", _root),
        ("binom dbinom tbinom", "{{", lambda node, l2tobj: f"C({l2tobj.node_arg_to_text(node=node, k=0)}, {l2tobj.node_arg_to_text(node=node, k=1)})"),
        ("overset underset stackrel", "{{", _annotation),
        (" ".join(_ACCENTS), "{", _accent),
        ("left right middle big Big bigg Bigg bigl bigr Bigl Bigr biggl biggr Biggl Biggr", "{", _delimiter),
        ("operatorname", "*{", lambda node, l2tobj: l2tobj.node_arg_to_text(node=node, k=1)),
        ("boxed", "{", lambda node, l2tobj: f"[{l2tobj.node_arg_to_text(node=node, k=0)}]"),
        ("overbrace underbrace", "{", lambda node, l2tobj: f"{node.macroname}({l2tobj.node_arg_to_text(node=node, k=0)})"),
        ("pmod", "{", lambda node, l2tobj: f" (mod {l2tobj.node_arg_to_text(node=node, k=0)})"),
        ("input include includegraphics usepackage newcommand renewcommand", "", _keep_source),
        ("bmod mod", "", " mod "),
        ("colon", "", ":"),
        ("argmax argmin arg sgn det dim exp sin cos tan log ln lim", "", _named_operator),
        ("prime", "", "′"),
        ("displaystyle textstyle scriptstyle scriptscriptstyle limits nolimits", "", lambda node: ""),
    ):
        for name in names.split():
            commands[name] = arguments, render

    output.add_context_category(
        category="terminal-math",
        macros=[MacroTextSpec(macroname=name, simplify_repl=render) for name, (_, render) in commands.items()],
        environments=[
            EnvironmentTextSpec(environmentname=name, simplify_repl=_matrix_text)
            for name in (*_MATRIX_DELIMITERS, *_EQUATION_ROWS)
        ],
        specials=[
            *(SpecialsTextSpec(specials_chars=char, simplify_repl=_script_text) for char in "^_"),
            SpecialsTextSpec(specials_chars="''", simplify_repl=_double_prime_or_quote),
        ],
        prepend=True,
    )
    syntax = syntax_context()
    syntax.add_context_category(
        category="terminal-math",
        macros=[MacroSpec(macroname=name, args_parser=args) for name, (args, _) in commands.items()],
        specials=[SpecialsSpec(specials_chars=char, args_parser=_ScriptArgumentParser(argspec="{")) for char in "^_"],
        prepend=True,
    )

    return syntax, output


def convert_latex_fragment(fragment: str) -> str:
    """Convert supported equations or preserve the entire source if it cannot be rendered"""
    syntax, output = _math_contexts()
    parser = _MathText(latex_context=output, strict_latex_spaces=True)
    walker = LatexWalker(s=fragment, latex_context=syntax, tolerant_parsing=False)

    try:
        nodes, _, _ = walker.get_latex_nodes(parsing_state=walker.make_parsing_state(in_math_mode=True))
        value = parser.nodelist_to_text(nodelist=nodes)
    except (LatexWalkerParseError, _UnsupportedMath):
        return fragment

    return value.strip("\n")
