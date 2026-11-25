from necli.infrastructure.documents.docx.models import ParaFormat


def paragraph_format_to_json(*, formatting: ParaFormat | None) -> dict | None:
    """Serialize paragraph formatting while retaining explicit false and zero values"""

    if formatting is None:
        return None

    fields = (
        ("align", "align"),
        ("line_spacing", "lineSpacing"),
        ("line_rule", "lineRule"),
        ("line_raw_twips", "lineRawTwips"),
        ("indent_left", "indentLeft"),
        ("indent_right", "indentRight"),
        ("indent_first_line", "indentFirstLine"),
        ("space_before", "spaceBefore"),
        ("space_after", "spaceAfter"),
        ("page_break_before", "pageBreakBefore"),
        ("keep_next", "keepNext"),
        ("keep_lines", "keepLines"),
        ("widow_control", "widowControl"),
        ("contextual_spacing", "contextualSpacing"),
        ("shading_fill", "shadingFill"),
        ("borders", "borders"),
        ("tab_stops", "tabStops"),
        ("drop_cap", "dropCap"),
        ("bidi", "bidi"),
    )
    result = {}

    for attribute, key in fields:
        value = getattr(formatting, attribute)

        if value is not None:
            result[key] = value

    return result
