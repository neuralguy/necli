from necli.infrastructure.documents.docx.models import ParaFormat

_PARAGRAPH_FORMAT_KEYS = {
    "align": "align",
    "line_spacing": "lineSpacing",
    "line_rule": "lineRule",
    "line_raw_twips": "lineRawTwips",
    "indent_left": "indentLeft",
    "indent_right": "indentRight",
    "indent_first_line": "indentFirstLine",
    "space_before": "spaceBefore",
    "space_after": "spaceAfter",
    "page_break_before": "pageBreakBefore",
    "keep_next": "keepNext",
    "keep_lines": "keepLines",
    "widow_control": "widowControl",
    "contextual_spacing": "contextualSpacing",
    "shading_fill": "shadingFill",
    "borders": "borders",
    "tab_stops": "tabStops",
    "drop_cap": "dropCap",
    "bidi": "bidi",
}
_PARAGRAPH_FORMAT_ATTRIBUTES = {
    key: attr for attr, public_key in _PARAGRAPH_FORMAT_KEYS.items()
    for key in (attr, public_key)
}


def paragraph_format_from_json(*, values: dict) -> ParaFormat:
    """Read paragraph properties from public keys or internal attribute names"""
    return ParaFormat(**{
        _PARAGRAPH_FORMAT_ATTRIBUTES[key]: value
        for key, value in values.items()
        if key in _PARAGRAPH_FORMAT_ATTRIBUTES and value is not None
    })


def paragraph_format_to_json(*, formatting: ParaFormat | None) -> dict | None:
    """Serialize paragraph formatting while retaining explicit false and zero values"""

    if formatting is None:
        return None

    result = {}

    for attribute, key in _PARAGRAPH_FORMAT_KEYS.items():
        value = getattr(formatting, attribute)

        if value is not None:
            result[key] = value

    return result
