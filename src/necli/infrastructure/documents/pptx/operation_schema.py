from typing import Any

from necli.infrastructure.documents.pptx.charts import CHART_TYPES
from necli.infrastructure.documents.pptx.operations import PICTURE_ARGUMENTS


def _object(properties: dict[str, Any], *required: str, **constraints: Any) -> dict[str, Any]:
    """Define an operation object with explicit allowed properties"""
    return {
        "type": "object", "properties": properties, "required": list(required),
        "additionalProperties": False, **constraints,
    }


def _operations() -> dict[str, Any]:
    """Define the local contract for each supported presentation edit"""
    integer = {"type": "integer"}
    positive = {**integer, "minimum": 1}
    index = {**integer, "minimum": 0}
    string = {"type": "string"}
    identifier = {**string, "minLength": 1}
    boolean = {"type": "boolean"}
    number = {"type": "number"}
    fraction = {**number, "minimum": 0, "maximum": 1}
    # Matches an RGB or RGBA hex color with an optional leading hash
    color = {**string, "pattern": r"^#?[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?$"}
    transform = _object(properties={
        "x": integer, "y": integer, "cx": index, "cy": index, "rot": integer,
        "flip_h": boolean, "flip_v": boolean,
    })
    align = {"enum": ["left", "center", "right", "justify"]}
    font = {
        "font_size": {**number, "minimum": 1, "maximum": 4000}, "font_family": identifier, "color": color,
        **{key: boolean for key in ("bold", "italic", "underline", "strike")},
    }
    paragraph = _object(properties={
        "align": align, "level": {**index, "maximum": 8}, "mar_l": index, "indent": integer,
        "line_height": {**number, "exclusiveMinimum": 0},
        "bullet": {"oneOf": [
            _object({"type": {"const": "none"}}, "type"),
            _object({"type": {"const": "char"}, "char": {**string, "minLength": 1, "maxLength": 1}}, "type"),
            _object({"type": {"const": "number"}, "num_type": {"enum": ["arabicPeriod", "arabicParenR", "alphaLcPeriod", "alphaUcPeriod", "romanLcPeriod", "romanUcPeriod"]}}, "type"),
        ]},
        **{key: {**number, "minimum": 0} for key in ("line_exact", "space_before", "space_after")},
    }, **{"not": {"required": ["line_height", "line_exact"]}})
    fill = _object({
        "type": {"enum": ["none", "solid", "gradient", "pattern"]},
        "color": color, "angle": number, "path": {"enum": ["circle", "rect", "shape"]},
        "preset": string, "fg": color, "bg": color,
        "stops": {"type": "array", "minItems": 2, "items": _object({"pos": fraction, "color": color}, "pos", "color")},
    }, "type", allOf=[
        {"if": {"properties": {"type": {"const": kind}}}, "then": {"required": [field]}}
        for kind, field in (("solid", "color"), ("gradient", "stops"))
    ])
    end = _object(properties={
        "type": {"enum": ["none", "triangle", "stealth", "diamond", "oval", "arrow"]},
        **{key: {"enum": ["sm", "med", "lg"]} for key in ("w", "len")},
    })
    stroke = _object(properties={
        "width": index, "fill": fill, "cap": {"enum": ["flat", "rnd", "sq"]}, "dash": identifier,
        "head_end": end, "tail_end": end,
    })
    slide = {"slide_index": index}
    target = {**slide, "element_id": identifier}
    drawing = {**slide, "transform": transform, "name": string}
    categories = {"type": "array", "minItems": 1, "items": string}
    series = {"type": "array", "minItems": 1, "items": _object({
        "name": string, "values": {"type": "array", "items": {"type": ["number", "null"]}},
    }, "name", "values")}
    chart_data = {"categories": categories, "series": series}
    rgb = {**string, "minLength": 6, "maxLength": 7, "pattern": color["pattern"]}
    styled_series = {**series, "items": {**series["items"], "properties": {**series["items"]["properties"], "color": rgb}}}
    cell = {**target, "row": index, "column": index}
    cell_required = ("slide_index", "element_id", "row", "column")
    dimensions = {name: {"type": "array", "minItems": 1, "items": positive} for name in ("col_widths", "row_heights")}
    image = {"image_path": identifier, "data_base64": identifier, "extension": identifier}
    binding = _object({"element_id": identifier, "site": index}, "element_id", "site")
    entries = {
        "add_text": ({**drawing, "text": string, "style": _object(properties={**font, "align": align}),
                      "paragraphs": {"type": "array", "minItems": 1, "items": _object({
                          **paragraph["properties"], "runs": {"type": "array", "minItems": 1, "items": _object({"text": string, **font}, "text")},
                      }, "runs", **{"not": paragraph["not"]})}}, ("slide_index",)),
        "add_shape": ({**drawing, "shape": identifier, "fill": fill, "stroke": stroke, "text": string}, ("slide_index",)),
        "add_connector": ({**drawing, "transform": {**transform, "required": ["x", "y", "cx", "cy"]},
                           "start": binding, "end": binding, "stroke": stroke}, ("slide_index", "transform")),
        "add_picture": ({**drawing, **image}, ("slide_index",)),
        "replace_picture": ({**target, **image}, ("slide_index", "element_id")),
        "add_table": ({**drawing, "rows": {"type": "array", "minItems": 1, "items": {"type": "array", "minItems": 1, "items": {"type": ["string", "number"]}}},
                       **dimensions}, ("slide_index", "rows")),
        "add_chart": ({
            **drawing, **chart_data, "series": styled_series, "kind": {"enum": list(CHART_TYPES)}, "title": string,
            "point_colors": {"type": "array", "minItems": 1, "items": rgb}, "legend": boolean, "data_labels": boolean,
        }, ("slide_index", "kind", "categories", "series")),
        "set_chart_data": ({**target, **chart_data}, ("slide_index", "element_id", "categories", "series")),
        "set_speaker_notes": ({**slide, "text": string}, ("slide_index", "text")),
        "set_hyperlink": ({**target, "url": identifier, "target_slide": index}, ("slide_index", "element_id")),
        "set_alt_text": ({**target, "text": string}, ("slide_index", "element_id", "text")),
        "set_text": ({**target, "text": string, "replace_all": boolean}, ("slide_index", "element_id", "text")),
        "replace_all": ({"search": identifier, "replacement": string, "case_sensitive": boolean}, ("search",)),
        **{name: ({**target, "patch": transform}, ("slide_index", "element_id", "patch")) for name in ("transform", "set_transform")},
        "set_fill": ({**target, "fill": fill}, ("slide_index", "element_id", "fill")),
        "set_stroke": ({**target, "stroke": stroke}, ("slide_index", "element_id")),
        "set_font": ({**target, "patch": _object(properties=font)}, ("slide_index", "element_id", "patch")),
        "set_text_frame": ({**target, "patch": _object(properties={
            "anchor": {"enum": ["top", "middle", "bottom"]}, "wrap": boolean,
            "autofit": {"enum": ["none", "shrink", "resize"]},
            "insets": _object(properties={edge: index for edge in ("l", "t", "r", "b")}),
        })}, ("slide_index", "element_id", "patch")),
        "set_paragraph_format": ({**target, "patch": paragraph, "paragraph_indices": {"type": "array", "items": index}}, ("slide_index", "element_id", "patch")),
        "edit_table_cell": ({**cell, "text": string, "font": _object(properties=font), "fill": fill}, cell_required),
        "insert_table_band": ({**target, "axis": {"enum": ["row", "column"]}, "index": index, "size": positive}, ("slide_index", "element_id", "axis", "index", "size")),
        "delete_table_band": ({**target, "axis": {"enum": ["row", "column"]}, "index": index}, ("slide_index", "element_id", "axis", "index")),
        "set_table_dimensions": ({**target, **dimensions}, ("slide_index", "element_id")),
        "merge_table_cells": ({**cell, "row_span": positive, "col_span": positive}, (*cell_required, "row_span", "col_span")),
        "unmerge_table_cells": (cell, cell_required),
        "delete_element": (target, ("slide_index", "element_id")),
        "reorder_element": ({**target, "to_index": index}, ("slide_index", "element_id", "to_index")),
        "align_elements": ({**slide, "element_ids": {"type": "array", "items": identifier, "minItems": 1, "uniqueItems": True},
                            "mode": {"enum": ["left", "center", "right", "top", "middle", "bottom"]},
                            "reference": {"enum": ["selection", "slide"]}}, ("slide_index", "element_ids", "mode")),
        "distribute_elements": ({**slide, "element_ids": {"type": "array", "items": identifier, "minItems": 3, "uniqueItems": True},
                                 "mode": {"enum": ["horizontal", "vertical"]},
                                 "reference": {"enum": ["selection", "slide"]}}, ("slide_index", "element_ids", "mode")),
        "group": ({**slide, "element_ids": {"type": "array", "items": identifier, "minItems": 2, "uniqueItems": True}, "name": string}, ("slide_index", "element_ids")),
        "ungroup": (target, ("slide_index", "element_id")),
        "set_picture_crop": ({**target, "src_rect": PICTURE_ARGUMENTS["src_rect"]}, ("slide_index", "element_id", "src_rect")),
        "set_picture_opacity": ({**target, "opacity": PICTURE_ARGUMENTS["opacity"]}, ("slide_index", "element_id", "opacity")),
        "set_slide_background": ({**slide, "color": color, "fill": fill}, ("slide_index",)),
        "set_slide_hidden": ({**slide, "hidden": boolean}, ("slide_index",)),
        "set_slide_layout": ({**slide, "layout": identifier}, ("slide_index", "layout")),
        "set_slide_name": ({**slide, "name": string}, ("slide_index", "name")),
        "set_slide_transition": ({**slide, "effect": {"enum": ["none", "fade", "push", "wipe", "cover", "pull", "cut", "dissolve", "random"]}, "speed": {"enum": ["slow", "med", "fast"]}, "direction": {"enum": ["l", "r", "u", "d"]}}, ("slide_index", "effect")),
        "duplicate_slide": ({**slide, "clear_text": boolean, "copy_notes": boolean}, ("slide_index",)),
        "insert_blank_slide": (slide, ("slide_index",)),
        "delete_slide": (slide, ("slide_index",)),
        "move_slide": ({"from_index": index, "to_index": index}, ("from_index", "to_index")),
        "set_slide_size": ({"cx": positive, "cy": positive}, ("cx", "cy")),
    }
    properties = {"op": {"type": "string", "enum": list(entries)}}
    conditions = []
    for name, (fields, required) in entries.items():
        conditions.append({
            "if": {"properties": {"op": {"const": name}}},
            "then": _object({"op": {}, **fields}, *required),
        })

    return {
        "type": "object", "properties": properties, "required": ["op"],
        "allOf": [*conditions, {
            "if": {"properties": {"op": {"const": "add_text"}}},
            "then": {"oneOf": [{"required": ["text"]}, {"required": ["paragraphs"], "properties": {"style": False}}]},
        }, {
            "if": {"properties": {"op": {"enum": ["add_picture", "replace_picture"]}}},
            "then": {"oneOf": [{"required": ["image_path"]}, {"required": ["data_base64"]}]},
        }, {
            "if": {"properties": {"op": {"const": "set_slide_background"}}},
            "then": {"not": {"required": ["color", "fill"]}},
        }, {
            "if": {"properties": {"op": {"const": "set_slide_transition"}}, "required": ["direction"]},
            "then": {"properties": {"effect": {"enum": ["push", "wipe", "cover", "pull"]}}},
        }, {
            "if": {"properties": {"op": {"const": "set_hyperlink"}}},
            "then": {"not": {"required": ["url", "target_slide"]}},
        }, {
            "if": {"properties": {"op": {"const": "set_table_dimensions"}}},
            "then": {"anyOf": [{"required": [key]} for key in dimensions]},
        }, {
            "if": {"properties": {"op": {"const": "edit_table_cell"}}},
            "then": {"anyOf": [{"required": [key]} for key in ("text", "font", "fill")]},
        }],
    }


OPERATION_SCHEMA = _operations()
