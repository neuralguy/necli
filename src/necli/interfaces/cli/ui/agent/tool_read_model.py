import os
import textwrap


def tool_title_arg(tool_name: str) -> str | None:
    """Return the argument used as the compact title for one tool"""
    match tool_name:
        case "web_fetch":
            return "urls"
        case "web_search":
            return "queries"
        case "search_sessions":
            return "query"
        case "skill":
            return "name"
        case "poll":
            return "question"
        case "subagent":
            return "role"
        case "workflow":
            return "workflow"
        case "expand_tool_result" | "tasks":
            return "id"
        case "read" | "docx" | "pptx":
            return "path"
        case _:
            return None


def compact_content(text: str, *, head: int, tail: int) -> str:
    """Collapse large text to explicit head and tail sections"""
    lines = text.split("\n")
    total = len(lines)

    if total <= head + tail + 2:
        return text

    skipped = total - head - tail
    if tail:
        tail_lines = lines[-tail:]
    else:
        tail_lines = []
    return "\n".join(lines[:head]) + f"\n\n… {skipped} lines\n\n" + "\n".join(tail_lines)


def relative_display_path(path: str, *, workdir: str) -> str:
    """Shorten project-contained absolute paths for display"""
    if not path or not os.path.isabs(path):
        return path

    relative = os.path.relpath(path, workdir)

    if relative != ".." and not relative.startswith(".." + os.sep):
        return relative

    return path


def format_path_for_title(
    path: object, *, workdir: str, pluralize
) -> str:
    """Format one path or path collection for a compact title"""
    if isinstance(path, (list, tuple)):
        names: list[str] = []

        for item in path:
            display_item = item

            if isinstance(item, dict):
                display_item = item.get("path", str(item))

            if display_item:
                names.append(relative_display_path(path=str(display_item), workdir=workdir))

        if not names:
            return ""

        if len(names) == 1:
            return names[0]

        return f"{len(names)} {pluralize(count=len(names), singular='file', plural='files')}"

    if isinstance(path, dict):
        path = path.get("path", str(path))

    if not path:
        return ""

    return relative_display_path(path=str(path), workdir=workdir)


def compact_display_value(value: str, *, expanded: bool, head: int, tail: int) -> str:
    """Compact one text argument using explicit preview state"""
    if expanded:
        return value

    return compact_content(text=value, head=head, tail=tail)


def prepare_display_args(
    args: dict, *, expanded: bool, head: int, tail: int
) -> dict:
    """Normalize tool arguments for terminal presentation"""
    display_args = dict(args)

    if "b64" in display_args:
        display_args["b64"] = f"({len(display_args['b64'])} chars base64)"

    if "content" in display_args and isinstance(display_args["content"], str):
        display_args["content"] = compact_display_value(
            value=display_args["content"], expanded=expanded, head=head, tail=tail
        )

    if "patches" in display_args and isinstance(display_args["patches"], list):
        compact_patches = []

        for patch in display_args["patches"]:
            if not isinstance(patch, dict):
                compact_patches.append(patch)
                continue

            compact_patch = dict(patch)

            for key in ("find", "replace"):
                if key in compact_patch and isinstance(compact_patch[key], str):
                    compact_patch[key] = compact_display_value(
                        value=textwrap.dedent(compact_patch[key]),
                        expanded=expanded,
                        head=head,
                        tail=tail,
                    )

            compact_patches.append(compact_patch)

        display_args["patches"] = compact_patches

    return display_args
