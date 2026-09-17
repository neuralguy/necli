"""Apply targeted file edits through sequential find and replace patches

Functions:
    _normalize_line - Normalize tabs and repeated whitespace for fuzzy comparison
    _detect_eol - Detect the line ending used by a matched text window
    _node_range - Return the complete source range occupied by a Python syntax node
    _python_tree - Parse Python source and return its syntax tree when valid
    _python_context_range - Return the structural Python range that owns a change
    _python_docstring_ranges - Return docstring ranges from a Python syntax tree
    _is_python_docstring_change - Report whether changed lines remain inside docstrings
    _is_complete_python_declaration_change - Report whether a range consists of whole module or class statements
    _brace_ranges - Return balanced brace ranges while ignoring strings and comments
    _is_complete_top_level_code_change - Report whether a range is a complete top-level code construct
    _is_comment_only_change - Report whether every changed line is comment text
    _indent_ranges - Return indentation-delimited block ranges
    _paragraph_ranges - Return nonblank paragraph ranges
    _context_bounds - Select a suitable logical range around a change
    _context_budget - Return an adaptive logical-context line budget
    _context_lines - Build shared unchanged context around one diff opcode
    _apply_window - Replace a fuzzy-matched text window while preserving formatting context
    _normalized_window - Find one unique window after whitespace normalization
    _approximate_window - Find one unique high-confidence window for stale context
    _fuzzy_find_replace - Apply the first safe fuzzy replacement strategy
    _reveal_ws - Make invisible whitespace characters visible in diagnostics
    _line_of - Return the one-based line containing a text fragment
    _build_patch_changes - Build line-level change hunks and accurate line statistics
    _close_match_hint - Build a nearest-match diagnostic for a failed patch
    patch_file - Apply all matching requested patches and report failures
"""

import ast
import difflib

from agent.workspace import resolve_path
from config.atomic import atomic_write_text
from config.logger import logger
from tools.runtime.models import ToolCall, ToolResult


def _normalize_line(line: str) -> str:
    """Normalize tabs and repeated whitespace for fuzzy comparison"""
    return " ".join(line.expandtabs(4).split())


def _detect_eol(lines: list[str]) -> str:
    """Detect the line ending used by a matched text window"""
    for line in lines:
        if line.endswith("\r\n"):
            return "\r\n"

        if line.endswith("\n"):
            return "\n"

        if line.endswith("\r"):
            return "\r"

    return "\n"


def _node_range(node: ast.AST) -> tuple[int, int]:
    """Return the complete source range occupied by a Python syntax node"""
    start = int(node.lineno) - 1
    decorators = getattr(node, "decorator_list", [])

    if decorators:
        start = min(start, *(int(decorator.lineno) - 1 for decorator in decorators))

    return start, int(node.end_lineno)


def _python_tree(lines: list[str]) -> ast.Module | None:
    """Parse Python source and return its syntax tree when valid"""
    try:
        return ast.parse(source="\n".join(lines))
    except SyntaxError:
        return None


def _python_context_range(
    lines: list[str],
    anchor_start: int,
    anchor_end: int,
) -> tuple[int, int, bool] | None:
    """Return the structural Python range that owns a change"""
    tree = _python_tree(lines=lines)

    if tree is None:
        return None

    control_types = (
        ast.If,
        ast.For,
        ast.AsyncFor,
        ast.While,
        ast.Try,
        ast.With,
        ast.AsyncWith,
        ast.Match,
    )
    declaration_types = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    expression_types = (ast.Call, ast.Dict, ast.List, ast.Set, ast.Tuple)
    controls = []
    declarations = []
    expressions = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt) or not hasattr(node, "end_lineno"):
            continue

        start, end = _node_range(node=node)

        if start > anchor_start or end < anchor_end:
            continue

        if isinstance(node, control_types):
            controls.append((start, end))
            continue

        if isinstance(node, declaration_types):
            declarations.append((start, end))
            continue

        value = None

        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
        elif isinstance(node, ast.Expr):
            value = node.value

        if isinstance(value, expression_types) and 1 < end - start <= 20:
            expressions.append((start, end))

    if controls:
        start, end = max(controls, key=lambda item: (item[1] - item[0], -item[0]))
        return start, end, False

    if expressions:
        start, end = min(expressions, key=lambda item: (item[1] - item[0], item[0]))
        return start, end, True

    if declarations:
        start, end = min(declarations, key=lambda item: (item[1] - item[0], item[0]))
        return start, end, False

    return None


def _python_docstring_ranges(lines: list[str]) -> list[tuple[int, int]]:
    """Return docstring ranges from a Python syntax tree"""
    tree = _python_tree(lines=lines)

    if tree is None:
        return []

    ranges = []

    for owner in ast.walk(tree):
        if not isinstance(owner, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue

        body = owner.body

        if not body or not isinstance(body[0], ast.Expr):
            continue

        value = body[0].value

        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            continue

        start, end = _node_range(node=body[0])
        ranges.append((start, end))

    return ranges


def _is_python_docstring_change(
    old_lines: list[str],
    new_lines: list[str],
    old_start: int,
    old_end: int,
    new_start: int,
    new_end: int,
) -> bool:
    """Report whether changed lines remain inside Python docstrings"""
    sides = (
        (old_lines, old_start, old_end),
        (new_lines, new_start, new_end),
    )
    changed_side = False

    for lines, start, end in sides:
        while start < end and not lines[start].strip():
            start += 1

        while end > start and not lines[end - 1].strip():
            end -= 1

        if start == end:
            continue

        changed_side = True

        if not any(
            range_start <= start and range_end >= end
            for range_start, range_end in _python_docstring_ranges(lines=lines)
        ):
            return False

    return changed_side


def _is_complete_python_declaration_change(
    lines: list[str],
    change_start: int,
    change_end: int,
) -> bool:
    """Report whether a range consists of whole module or class statements"""
    tree = _python_tree(lines=lines)

    if tree is None:
        return False

    while change_start < change_end and not lines[change_start].strip():
        change_start += 1

    while change_end > change_start and not lines[change_end - 1].strip():
        change_end -= 1

    for owner in ast.walk(tree):
        if not isinstance(owner, (ast.Module, ast.ClassDef)):
            continue

        covered_lines: set[int] = set()

        for node in owner.body:
            start, end = _node_range(node=node)

            if start < change_start or end > change_end:
                continue

            covered_lines.update(range(start, end))

        if covered_lines and all(
            index in covered_lines
            for index in range(change_start, change_end)
            if lines[index].strip()
        ):
            return True

    return False


def _brace_ranges(lines: list[str]) -> list[tuple[int, int]]:
    """Return balanced brace ranges while ignoring strings and comments"""
    ranges = []
    stack: list[tuple[int, bool]] = []
    interpolation_levels: list[int] = []
    quote = ""
    escaped = False
    block_comment = False

    for line_index, line in enumerate(lines):
        index = 0

        while index < len(line):
            character = line[index]
            following = line[index : index + 2]

            if block_comment:
                if following == "*/":
                    block_comment = False
                    index += 2
                    continue

                index += 1
                continue

            if quote:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif quote == "`" and following == "${":
                    stack.append((line_index, False))
                    interpolation_levels.append(len(stack))
                    quote = ""
                    index += 2
                    continue
                elif character == quote:
                    quote = ""

                index += 1
                continue

            if following == "/*":
                block_comment = True
                index += 2
                continue

            if following == "//":
                break

            if character in {"'", '"', "`"}:
                quote = character
            elif character == "{":
                stack.append((line_index, True))
            elif character == "}" and stack:
                start, include_range = stack.pop()

                if include_range:
                    ranges.append((start, line_index + 1))

                if interpolation_levels and len(stack) < interpolation_levels[-1]:
                    interpolation_levels.pop()
                    quote = "`"

            index += 1

        if quote != "`":
            quote = ""
            escaped = False

    return ranges


def _is_complete_top_level_code_change(
    lines: list[str],
    change_start: int,
    change_end: int,
) -> bool:
    """Report whether a range is a complete top-level code construct"""
    changed_lines = lines[change_start:change_end]

    while changed_lines and not changed_lines[0].strip():
        changed_lines = changed_lines[1:]

    while changed_lines and not changed_lines[-1].strip():
        changed_lines = changed_lines[:-1]

    if not changed_lines or changed_lines[0] != changed_lines[0].lstrip():
        return False

    first_line = changed_lines[0].lstrip()
    brace_ranges = _brace_ranges(lines=changed_lines)
    complete_braces = [start for start, end in brace_ranges if end == len(changed_lines)]

    if complete_braces:
        brace_start = min(complete_braces)
        header = " ".join(line.strip() for line in changed_lines[: brace_start + 1])
        control_prefixes = (
            "catch ",
            "do ",
            "else ",
            "for ",
            "if ",
            "lock ",
            "match ",
            "switch ",
            "synchronized ",
            "try ",
            "while ",
            "with ",
        )

        if header.startswith(control_prefixes):
            return False

        if any(line.rstrip().endswith(";") for line in changed_lines[:brace_start]):
            return False

        declaration_prefixes = (
            "abstract ",
            "annotation ",
            "async ",
            "class ",
            "data ",
            "enum ",
            "export ",
            "extern ",
            "final ",
            "fn ",
            "fun ",
            "impl ",
            "interface ",
            "internal ",
            "macro_rules! ",
            "mod ",
            "namespace ",
            "object ",
            "open ",
            "private ",
            "protected ",
            "pub ",
            "public ",
            "record ",
            "sealed ",
            "static ",
            "struct ",
            "template ",
            "trait ",
            "union ",
            "unsafe ",
        )

        if header.startswith(declaration_prefixes):
            return True

        return "(" in header and not header.rstrip().endswith("=> {")

    if len(changed_lines) != 1:
        return False

    if first_line.startswith(
        (
            "const ",
            "extern ",
            "final ",
            "import ",
            "let ",
            "package ",
            "static ",
            "type ",
            "typealias ",
            "use ",
            "val ",
            "var ",
        )
    ):
        return True

    return "=" in first_line and first_line.rstrip().endswith(";")


def _is_comment_only_change(
    old_lines: list[str],
    new_lines: list[str],
    old_start: int,
    old_end: int,
    new_start: int,
    new_end: int,
    suffix: str,
) -> bool:
    """Report whether every changed line is comment text for the source language"""
    line_markers: tuple[str, ...] = ()

    if suffix in {".bash", ".ex", ".exs", ".fish", ".pl", ".ps1", ".py", ".r", ".rb", ".sh"}:
        line_markers = ("#",)
    elif suffix in {
        ".c",
        ".cc",
        ".cjs",
        ".cpp",
        ".cs",
        ".cxx",
        ".dart",
        ".fs",
        ".fsx",
        ".go",
        ".groovy",
        ".h",
        ".hpp",
        ".java",
        ".js",
        ".jsx",
        ".kt",
        ".kts",
        ".mjs",
        ".php",
        ".rs",
        ".scala",
        ".sol",
        ".swift",
        ".ts",
        ".tsx",
        ".zig",
    }:
        line_markers = ("//",)
    elif suffix in {".hs", ".lua", ".sql"}:
        line_markers = ("--",)
    elif suffix in {".asm", ".clj", ".cljs"}:
        line_markers = (";",)
    elif suffix in {".erl", ".hrl"}:
        line_markers = ("%",)

    supports_block_comments = suffix in {
        ".c",
        ".cc",
        ".cjs",
        ".cpp",
        ".cs",
        ".cxx",
        ".dart",
        ".fs",
        ".fsx",
        ".go",
        ".groovy",
        ".h",
        ".hpp",
        ".java",
        ".js",
        ".jsx",
        ".kt",
        ".kts",
        ".mjs",
        ".php",
        ".rs",
        ".scala",
        ".sol",
        ".sql",
        ".swift",
        ".ts",
        ".tsx",
    }

    if not line_markers and not supports_block_comments:
        return False

    def comment_lines(lines: list[str], start: int, end: int) -> bool:
        """Report whether one nonempty range contains only comments and blank lines"""
        if start == end:
            return True

        in_block = False

        for index, line in enumerate(lines[:end]):
            stripped = line.strip()

            if not stripped:
                continue

            if in_block:
                if "*/" in stripped:
                    in_block = False
                    trailing = stripped.split("*/", maxsplit=1)[1].strip()

                    if start <= index < end and trailing:
                        return False

                continue

            if supports_block_comments and stripped.startswith("/*"):
                trailing = stripped[2:]
                in_block = "*/" not in trailing

                if not in_block:
                    trailing = trailing.split("*/", maxsplit=1)[1].strip()

                    if start <= index < end and trailing:
                        return False

                continue

            if start <= index < end and not stripped.startswith(line_markers):
                return False

        return True

    return comment_lines(lines=old_lines, start=old_start, end=old_end) and comment_lines(
        lines=new_lines,
        start=new_start,
        end=new_end,
    )


def _indent_ranges(lines: list[str]) -> list[tuple[int, int]]:
    """Return indentation-delimited block ranges"""
    ranges = []

    for start, line in enumerate(lines):
        stripped = line.rstrip()

        if not stripped.endswith(":"):
            continue

        indentation = len(line) - len(line.lstrip())
        end = start + 1

        for index in range(start + 1, len(lines)):
            candidate = lines[index]

            if not candidate.strip():
                end = index + 1
                continue

            candidate_indentation = len(candidate) - len(candidate.lstrip())

            if candidate_indentation <= indentation:
                break

            end = index + 1

        if end > start + 1:
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1

            ranges.append((start, end))

    return ranges


def _paragraph_ranges(lines: list[str]) -> list[tuple[int, int]]:
    """Return nonblank paragraph ranges"""
    ranges = []
    start = 0

    while start < len(lines):
        while start < len(lines) and not lines[start].strip():
            start += 1

        end = start

        while end < len(lines) and lines[end].strip():
            end += 1

        if end > start:
            ranges.append((start, end))

        start = end + 1

    return ranges


def _context_bounds(
    lines: list[str],
    change_start: int,
    change_end: int,
    suffix: str,
    budget: int,
) -> tuple[int, int, bool]:
    """Select a suitable logical range around a change"""
    if not lines:
        return 0, 0, False

    anchor_start = min(change_start, len(lines) - 1)
    anchor_end = max(anchor_start + 1, min(change_end, len(lines)))
    maximum_range_size = anchor_end - anchor_start + budget

    structural_ranges = ()

    if suffix == ".py":
        python_range = _python_context_range(
            lines=lines,
            anchor_start=anchor_start,
            anchor_end=anchor_end,
        )

        if python_range is not None:
            start, end, complete_expression = python_range

            if complete_expression or end - start <= maximum_range_size:
                return start, end, complete_expression

        if _python_tree(lines=lines) is None:
            structural_ranges = (_indent_ranges(lines=lines),)
    else:
        structural_ranges = (_brace_ranges(lines=lines), _indent_ranges(lines=lines))

    for ranges in structural_ranges:
        candidates = [
            (start, end)
            for start, end in ranges
            if start <= anchor_start
            and end >= anchor_end
            and end - start <= maximum_range_size
        ]

        if candidates:
            start, end = max(candidates, key=lambda item: (item[1] - item[0], -item[0]))
            return start, end, False

    paragraph_candidates = [
        (start, end)
        for start, end in _paragraph_ranges(lines=lines)
        if start <= anchor_start and end >= anchor_end and end - start <= maximum_range_size
    ]

    if paragraph_candidates:
        start, end = max(
            paragraph_candidates,
            key=lambda item: (item[1] - item[0], -item[0]),
        )
        return start, end, False

    before = budget // 2
    after = budget - before
    start = max(0, anchor_start - before)
    end = min(len(lines), anchor_end + after)
    return start, end, False


def _context_budget(old_count: int, new_count: int) -> int:
    """Return an adaptive logical-context line budget"""
    change_size = max(old_count, new_count, 1)
    return min(60, max(12, change_size * 2))


def _context_lines(
    old_lines: list[str],
    new_lines: list[str],
    opcodes: list[tuple[str, int, int, int, int]],
    opcode_index: int,
    suffix: str,
) -> tuple[list[str], list[str]]:
    """Build shared unchanged context around one diff opcode"""
    _, i1, i2, j1, j2 = opcodes[opcode_index]
    budget = _context_budget(old_count=i2 - i1, new_count=j2 - j1)
    old_start, old_end, old_complete_expression = _context_bounds(
        lines=old_lines,
        change_start=i1,
        change_end=i2,
        suffix=suffix,
        budget=budget,
    )
    new_start, new_end, new_complete_expression = _context_bounds(
        lines=new_lines,
        change_start=j1,
        change_end=j2,
        suffix=suffix,
        budget=budget,
    )
    available_before = max(i1 - old_start, j1 - new_start)
    available_after = max(old_end - i2, new_end - j2)
    before_count = available_before
    after_count = available_after

    if (
        not old_complete_expression
        and not new_complete_expression
        and before_count + after_count > budget
    ):
        before_count = min(available_before, budget // 2)
        after_count = min(available_after, budget - before_count)
        before_count = min(available_before, budget - after_count)
    before_lines: list[str] = []
    after_lines: list[str] = []

    if opcode_index > 0 and opcodes[opcode_index - 1][0] == "equal":
        equal_start = opcodes[opcode_index - 1][1]
        before_lines = old_lines[max(equal_start, i1 - before_count) : i1]

    if opcode_index + 1 < len(opcodes) and opcodes[opcode_index + 1][0] == "equal":
        equal_end = opcodes[opcode_index + 1][2]
        after_lines = old_lines[i2 : min(equal_end, i2 + after_count)]

    return before_lines, after_lines


def _apply_window(
    text_lines: list[str],
    find_lines: list[str],
    replace: str,
    start: int,
) -> str | None:
    """Replace a fuzzy-matched text window while preserving formatting context"""
    count = len(find_lines)
    original_indent = len(text_lines[start]) - len(text_lines[start].lstrip())
    replacement_lines = replace.splitlines()
    if replacement_lines:
        find_indent = len(find_lines[0]) - len(find_lines[0].lstrip())
        indent_difference = original_indent - find_indent
        if indent_difference > 0:
            padding = " " * indent_difference
            indented_lines = []
            for line in replacement_lines:
                if line.strip():
                    line = padding + line

                indented_lines.append(line)

            replacement_lines = indented_lines
        elif indent_difference < 0:
            cut = -indent_difference
            for line in replacement_lines:
                if line.strip() and (line[:cut].strip() or "\t" in line[:cut]):
                    return None

            dedented_lines = []
            for line in replacement_lines:
                if line.strip():
                    line = line[cut:]

                dedented_lines.append(line)

            replacement_lines = dedented_lines

    window = text_lines[start : start + count]
    eol = _detect_eol(lines=window)
    replacement = eol.join(replacement_lines)
    if window[-1].endswith(("\n", "\r")) and replacement:
        if not replacement.endswith(("\n", "\r")):
            replacement += eol

    return "".join([*text_lines[:start], replacement, *text_lines[start + count :]])


def _normalized_window(text_lines: list[str], find_lines: list[str]) -> int | None:
    """Find one unique window after whitespace normalization"""
    count = len(find_lines)
    normalized_find = [_normalize_line(line=line) for line in find_lines]
    normalized_text = [_normalize_line(line=line.rstrip("\r\n")) for line in text_lines]
    matches = []
    for start in range(len(text_lines) - count + 1):
        if normalized_text[start : start + count] == normalized_find:
            matches.append(start)

    if len(matches) != 1:
        return None

    return matches[0]


def _approximate_window(text_lines: list[str], find_lines: list[str]) -> int | None:
    """Find one unique high-confidence window for stale context"""
    count = len(find_lines)
    target = "\n".join(_normalize_line(line=line) for line in find_lines)
    if count == 1 and len(target) < 16:
        return None

    scored = []
    for start in range(len(text_lines) - count + 1):
        candidate = "\n".join(
            _normalize_line(line=line.rstrip("\r\n")) for line in text_lines[start : start + count]
        )
        ratio = difflib.SequenceMatcher(
            isjunk=None,
            a=target,
            b=candidate,
            autojunk=False,
        ).ratio()
        scored.append((ratio, start))

    if not scored:
        return None

    scored.sort(reverse=True)
    best_ratio, best_start = scored[0]
    if count == 1:
        threshold = 0.90
    else:
        threshold = 0.86

    if best_ratio < threshold:
        return None

    if len(scored) > 1:
        second_ratio = scored[1][0]
        if second_ratio >= threshold and best_ratio - second_ratio < 0.035:
            return None

    return best_start


def _fuzzy_find_replace(text: str, find: str, replace: str) -> tuple[str, bool]:
    """Apply the first safe fuzzy replacement strategy"""
    find_lines = find.splitlines()
    text_lines = text.splitlines(keepends=True)
    start = _normalized_window(text_lines=text_lines, find_lines=find_lines)
    if start is None:
        start = _approximate_window(text_lines=text_lines, find_lines=find_lines)

    if start is None:
        return text, False

    result = _apply_window(
        text_lines=text_lines,
        find_lines=find_lines,
        replace=replace,
        start=start,
    )
    if result is None:
        return text, False

    return result, True


def _reveal_ws(line: str) -> str:
    """Make invisible whitespace characters visible in diagnostics"""
    line = line.replace("\r", "↵")
    stripped = line.rstrip(" \t")
    trailing = line[len(stripped) :]
    body = stripped.replace("\t", "»   ")
    trailing = trailing.replace("\t", "»   ").replace(" ", "·")
    return body + trailing


def _line_of(text: str, needle: str) -> int:
    """Return the one-based line containing a text fragment"""
    idx = text.find(needle)
    if idx < 0:
        return 1
    return text.count("\n", 0, idx) + 1


def _build_patch_changes(
    original: str,
    modified: str,
    suffix: str,
) -> tuple[list[dict], int, int, int]:
    """Build line hunks and exact replacement, insertion, and deletion statistics"""
    old_lines = original.splitlines()
    new_lines = modified.splitlines()
    matcher = difflib.SequenceMatcher(
        isjunk=None,
        a=old_lines,
        b=new_lines,
        autojunk=False,
    )
    changes: list[dict] = []
    changed = 0
    added = 0
    removed = 0
    opcodes = matcher.get_opcodes()

    for index, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            continue

        old_count = i2 - i1
        new_count = j2 - j1

        if tag == "replace":
            changed += max(old_count, new_count)
        elif tag == "insert":
            added += new_count
        elif tag == "delete":
            removed += old_count

        declaration_lines = old_lines
        declaration_start = i1
        declaration_end = i2

        if tag == "insert":
            declaration_lines = new_lines
            declaration_start = j1
            declaration_end = j2

        if _is_comment_only_change(
            old_lines=old_lines,
            new_lines=new_lines,
            old_start=i1,
            old_end=i2,
            new_start=j1,
            new_end=j2,
            suffix=suffix,
        ):
            before_lines = []
            after_lines = []
        elif suffix == ".py" and _is_python_docstring_change(
            old_lines=old_lines,
            new_lines=new_lines,
            old_start=i1,
            old_end=i2,
            new_start=j1,
            new_end=j2,
        ):
            before_lines = []
            after_lines = []
        elif suffix not in {
            ".asm",
            ".bash",
            ".c",
            ".cc",
            ".cjs",
            ".clj",
            ".cljs",
            ".cpp",
            ".cs",
            ".cxx",
            ".dart",
            ".erl",
            ".ex",
            ".exs",
            ".fish",
            ".fs",
            ".fsx",
            ".go",
            ".groovy",
            ".h",
            ".hpp",
            ".hrl",
            ".hs",
            ".java",
            ".js",
            ".jsx",
            ".kt",
            ".kts",
            ".lua",
            ".mjs",
            ".ml",
            ".mli",
            ".nim",
            ".php",
            ".pl",
            ".ps1",
            ".py",
            ".r",
            ".rb",
            ".rs",
            ".s",
            ".scala",
            ".sh",
            ".sol",
            ".sql",
            ".swift",
            ".ts",
            ".tsx",
            ".v",
            ".zig",
        }:
            before_lines = []
            after_lines = []
        elif suffix == ".py" and all(
            _is_complete_python_declaration_change(
                lines=lines,
                change_start=start,
                change_end=end,
            )
            for lines, start, end in (
                (old_lines, i1, i2),
                (new_lines, j1, j2),
            )
            if start < end
        ):
            before_lines = []
            after_lines = []
        elif (
            suffix != ".py"
            and tag in {"delete", "insert"}
            and _is_complete_top_level_code_change(
                lines=declaration_lines,
                change_start=declaration_start,
                change_end=declaration_end,
            )
        ):
            before_lines = []
            after_lines = []
        else:
            before_lines, after_lines = _context_lines(
                old_lines=old_lines,
                new_lines=new_lines,
                opcodes=opcodes,
                opcode_index=index,
                suffix=suffix,
            )

        changes.append(
            {
                "old_start": i1 + 1,
                "new_start": j1 + 1,
                "old_lines": old_lines[i1:i2],
                "new_lines": new_lines[j1:j2],
                "before_start": i1 - len(before_lines) + 1,
                "before_new_start": j1 - len(before_lines) + 1,
                "before_lines": before_lines,
                "after_old_start": i2 + 1,
                "after_new_start": j2 + 1,
                "after_lines": after_lines,
            }
        )
    return changes, changed, added, removed


def _close_match_hint(text: str, find: str) -> str:
    """Build actionable nearest-match diagnostics for a failed patch"""
    try:
        find_lines = find.splitlines()
        if not find_lines:
            return ""
        file_lines = text.splitlines()
        matcher = difflib.get_close_matches(
            word=find_lines[0],
            possibilities=file_lines,
            n=1,
            cutoff=0.55,
        )
        if not matcher:
            return ""
        idx = file_lines.index(matcher[0])
        ctx_start = max(0, idx - 1)
        ctx_end = min(len(file_lines), idx + max(1, len(find_lines)) + 1)
        ctx = "\n".join(
            f"  {i + 1}: {_reveal_ws(line=ln)}"
            for i, ln in enumerate(file_lines[ctx_start:ctx_end], start=ctx_start)
        )
        legend = "(whitespace shown: »=tab, ·=trailing space, ↵=CR)"
        return (
            f"\n\nClosest match in the current file (around line {idx + 1}) {legend}:\n{ctx}"
            f"\n\nYour FIND starts with:\n  {_reveal_ws(line=find_lines[0])}"
            f"\nClosest file line:\n  {_reveal_ws(line=matcher[0])}"
        )
    except Exception:
        logger.debug("patch_file: close-match hint failed", exc_info=True)
        return ""


def patch_file(call: ToolCall) -> ToolResult:
    """Apply all matching requested patches and report failures"""
    args = call.args
    path_str = args["path"]
    path = resolve_path(path=path_str)
    if not path.exists():
        return ToolResult(
            name="patch_file",
            status="error",
            output=f"File not found: {path}",
            exit_code=1,
            command=call.command,
        )

    try:
        original = path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return ToolResult(
            name="patch_file",
            status="error",
            output=f"Read error: {e}",
            exit_code=1,
            command=call.command,
        )

    modified = original
    changes: list[str] = []
    failures: list[str] = []
    patch_changes: list[dict] = []
    line_starts: list[int] = []

    patches = args["patches"]

    for i, patch in enumerate(patches):
        find = patch["find"]
        replace = patch["replace"]
        if find in modified:
            line_starts.append(_line_of(text=modified, needle=find))
            before_patch = modified
            modified = modified.replace(find, replace, 1)

            for change in _build_patch_changes(
                original=before_patch,
                modified=modified,
                suffix=path.suffix.lower(),
            )[0]:
                change["patch_index"] = i
                patch_changes.append(change)

            changes.append(f"  patches[{i}] find/replace: applied 1")
            continue

        fuzzy_modified, found = _fuzzy_find_replace(
            text=modified,
            find=find,
            replace=replace,
        )
        if not found:
            failures.append(
                f"patches[{i}] could not be matched in the current file:\n"
                f"FIND:\n{find}\n\nREPLACE:\n{replace}"
                f"{_close_match_hint(text=modified, find=find)}"
            )
            patch_changes.append({"patch_index": i, "failed": True})
            continue

        before_patch = modified
        modified = fuzzy_modified

        for change in _build_patch_changes(
            original=before_patch,
            modified=modified,
            suffix=path.suffix.lower(),
        )[0]:
            change["patch_index"] = i
            patch_changes.append(change)

        changes.append(f"  patches[{i}] find/replace (fuzzy): applied 1")

    if modified == original:
        if failures:
            return ToolResult(
                name="patch_file",
                status="error",
                output=(
                    "PATCH FAILED — no patches could be applied. Re-read the affected lines and retry only these patches "
                    "with smaller, unique FIND blocks copied from the current file:\n\n"
                    + "\n\n".join(failures)
                ),
                exit_code=1,
                command=call.command,
                patch_changes=patch_changes,
            )

        return ToolResult(
            name="patch_file",
            status="ok",
            output=f"No changes in {path_str}",
            exit_code=0,
            command=call.command,
        )

    try:
        atomic_write_text(path, modified, encoding="utf-8")
    except Exception as e:
        logger.opt(exception=True).warning(f"patch_file write failed for {path_str}: {e}")
        return ToolResult(
            name="patch_file",
            status="error",
            output=f"Write error: {e}",
            exit_code=1,
            command=call.command,
        )

    _, changed, added, removed = _build_patch_changes(
        original=original,
        modified=modified,
        suffix=path.suffix.lower(),
    )

    stats_parts = []
    if changed:
        stats_parts.append(f"{changed} changed")

    if added:
        stats_parts.append(f"+{added} added")

    if removed:
        stats_parts.append(f"-{removed} removed")

    output_parts = [f"✓ {path_str} updated ({', '.join(stats_parts)})"]
    output_parts.extend(changes)

    logger.info(f"patch_file: {path_str} (+{added} -{removed} ~{changed}, sections={len(changes)})")

    if failures:
        output_parts.append(
            "PATCH FAILED — all matching patches were written. Re-read the affected lines and retry only these patches "
            "with smaller, unique FIND blocks copied from the current file:\n\n"
            + "\n\n".join(failures)
        )

    if not patch_changes:
        patch_changes = None

    result_line_starts = line_starts
    if not result_line_starts:
        result_line_starts = None

    if failures:
        status = "error"
        exit_code = 1
    else:
        status = "ok"
        exit_code = 0

    return ToolResult(
        name="patch_file",
        status=status,
        output="\n".join(output_parts),
        exit_code=exit_code,
        command=call.command,
        line_starts=result_line_starts,
        patch_changes=patch_changes,
    )
