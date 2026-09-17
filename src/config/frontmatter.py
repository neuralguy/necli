"""Parse YAML-like metadata blocks from Markdown text

Functions:
    parse_frontmatter: Separates normalized metadata from the remaining document body
"""

import re


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Separate normalized metadata from the remaining document body"""
    # Matches a leading --- block with newline-delimited metadata and a closing --- line
    match = re.match(
        pattern=r"\A---\s*\n(.*?)\n---\s*\n",
        string=text,
        flags=re.DOTALL,
    )

    if match is None:
        return {}, text

    metadata: dict[str, str] = {}

    for line in match.group(1).splitlines():
        if ":" not in line:
            continue

        key, value = line.split(":", maxsplit=1)
        metadata[key.strip().lower()] = value.strip()

    return metadata, text[match.end() :]
