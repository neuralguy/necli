"""OpenAI tools JSON schemas for all necli tools.

Used in API mode to pass native tools via the `tools` parameter
to an OpenAI-compatible API.

Schemas match what the parser in tools/parser.py accepts as args,
so execute_call can execute them unchanged.
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Iterator
from typing import Any

from tools.runtime.registry import (
    PLANNING_TOOLS as _PLANNING_TOOL_NAMES,
)
from tools.runtime.registry import (
    SWARM_TOOLS as _SWARM_TOOL_NAMES,
)


def _pptx_operation_schema() -> dict[str, Any]:
    """Describe PPTX edits deeply enough for provider-side tool generation.

    Some OpenAI-compatible providers discard keys that are not declared in an
    object schema.  An unstructured ``items: {type: object}`` consequently
    turns every generated operation into ``{}`` before necli receives it.
    """
    transform = {
        "type": "object",
        "properties": {
            "x": {"type": "integer"},
            "y": {"type": "integer"},
            "cx": {"type": "integer"},
            "cy": {"type": "integer"},
            "rot": {"type": "integer"},
            "flip_h": {"type": "boolean"},
            "flip_v": {"type": "boolean"},
        },
    }
    fill = {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": ["none", "solid", "gradient", "pattern"]},
            "color": {"type": "string"},
            "angle": {"type": "number"},
            "path": {"type": "string"},
            "preset": {"type": "string"},
            "fg": {"type": "string"},
            "bg": {"type": "string"},
            "stops": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "pos": {"type": "number"},
                        "color": {"type": "string"},
                    },
                    "required": ["pos", "color"],
                },
            },
        },
    }
    stroke = {
        "type": "object",
        "properties": {
            "width": {"type": "integer"},
            "fill": fill,
            "cap": {"type": "string"},
            "dash": {"type": "string"},
            "head_end": {
                "type": "object",
                "properties": {
                    "type": {"type": "string"},
                    "w": {"type": "string"},
                    "len": {"type": "string"},
                },
            },
            "tail_end": {
                "type": "object",
                "properties": {
                    "type": {"type": "string"},
                    "w": {"type": "string"},
                    "len": {"type": "string"},
                },
            },
        },
    }
    font_patch = {
        "type": "object",
        "properties": {
            "font_size": {"type": "number"},
            "font_family": {"type": "string"},
            "color": {"type": "string"},
            "bold": {"type": "boolean"},
            "italic": {"type": "boolean"},
            "underline": {"type": "boolean"},
            "strike": {"type": "boolean"},
            "align": {"type": "string", "enum": ["left", "center", "right", "justify"]},
        },
    }
    paragraph_patch = {
        "type": "object",
        "properties": {
            "align": {"type": "string", "enum": ["left", "center", "right", "justify"]},
            "level": {"type": "integer"},
            "line_height": {"type": "number"},
            "line_exact": {"type": "number"},
            "space_before": {"type": "number"},
            "space_after": {"type": "number"},
            "mar_l": {"type": "integer"},
            "indent": {"type": "integer"},
        },
    }
    patch = {
        "type": "object",
        "properties": {
            **transform["properties"],
            **font_patch["properties"],
            **paragraph_patch["properties"],
        },
        "description": "Transform, font, or paragraph fields appropriate for op.",
    }
    return {
        "type": "object",
        "properties": {
            "op": {
                "type": "string",
                "enum": [
                    "add_shape",
                    "add_text",
                    "add_picture",
                    "add_table",
                    "set_text",
                    "replace_all",
                    "transform",
                    "set_transform",
                    "set_fill",
                    "set_stroke",
                    "set_font",
                    "set_paragraph_format",
                    "edit_table_cell",
                    "delete_element",
                    "group",
                    "ungroup",
                    "set_picture_crop",
                    "set_picture_opacity",
                    "set_slide_background",
                    "set_slide_hidden",
                    "duplicate_slide",
                    "insert_blank_slide",
                    "delete_slide",
                    "move_slide",
                    "set_slide_size",
                ],
                "description": (
                    "Operation name. Required fields: add_shape/add_text/add_picture/add_table: slide_index plus content; "
                    "set_text/transform/set_fill/set_stroke/set_font/set_paragraph_format/delete_element: slide_index+element_id; "
                    "edit_table_cell: slide_index+element_id+row+column; group: slide_index+element_ids; ungroup: slide_index+element_id; "
                    "set_picture_crop/set_picture_opacity: slide_index+element_id+src_rect/opacity; "
                    "set_slide_background/set_slide_hidden: slide_index+color/hidden; duplicate_slide/delete_slide: existing slide_index; "
                    "insert_blank_slide: insertion slide_index in 0..slide_count, where slide_count appends; "
                    "move_slide: from_index+to_index; set_slide_size: cx+cy; replace_all: search+replacement."
                ),
            },
            "slide_index": {
                "type": "integer",
                "minimum": 0,
                "description": (
                    "Zero-based existing slide for element/slide operations. For insert_blank_slide only, this is the "
                    "destination position in 0..current slide_count inclusive; use current slide_count to append."
                ),
            },
            "element_id": {"type": "string", "description": "Stable id from read/inspect."},
            "element_ids": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 2,
                "description": "At least two top-level ids.",
            },
            "text": {"type": "string"},
            "name": {"type": "string"},
            "shape": {"type": "string"},
            "transform": transform,
            "patch": patch,
            "style": font_patch,
            "fill": fill,
            "stroke": stroke,
            "image_path": {"type": "string"},
            "data_base64": {"type": "string"},
            "extension": {"type": "string"},
            "rows": {
                "type": "array",
                "items": {
                    "type": "array",
                    "items": {"oneOf": [{"type": "string"}, {"type": "number"}]},
                },
            },
            "col_widths": {"type": "array", "items": {"type": "integer"}},
            "row_heights": {"type": "array", "items": {"type": "integer"}},
            "row": {"type": "integer", "minimum": 0},
            "column": {"type": "integer", "minimum": 0},
            "search": {"type": "string"},
            "replacement": {"type": "string"},
            "case_sensitive": {"type": "boolean"},
            "replace_all": {"type": "boolean"},
            "paragraph_indices": {"type": "array", "items": {"type": "integer", "minimum": 0}},
            "src_rect": {
                "type": "object",
                "properties": {
                    "l": {"type": "number"},
                    "t": {"type": "number"},
                    "r": {"type": "number"},
                    "b": {"type": "number"},
                },
            },
            "opacity": {"type": "number", "minimum": 0, "maximum": 1},
            "color": {"type": "string"},
            "hidden": {"type": "boolean"},
            "clear_text": {"type": "boolean"},
            "from_index": {
                "type": "integer",
                "minimum": 0,
                "description": "Source slide index for move_slide.",
            },
            "to_index": {
                "type": "integer",
                "minimum": 0,
                "description": "Destination slide index for move_slide.",
            },
            "cx": {"type": "integer"},
            "cy": {"type": "integer"},
        },
        "required": ["op"],
        "additionalProperties": False,
        "allOf": [
            {
                "if": {
                    "properties": {
                        "op": {
                            "enum": [
                                "add_shape",
                                "add_text",
                                "add_picture",
                                "add_table",
                                "set_text",
                                "transform",
                                "set_transform",
                                "set_fill",
                                "set_stroke",
                                "set_font",
                                "set_paragraph_format",
                                "edit_table_cell",
                                "delete_element",
                                "group",
                                "ungroup",
                                "set_picture_crop",
                                "set_picture_opacity",
                                "set_slide_background",
                                "set_slide_hidden",
                                "duplicate_slide",
                                "insert_blank_slide",
                                "delete_slide",
                            ]
                        }
                    },
                    "additionalProperties": True,
                },
                "then": {"required": ["slide_index"]},
            },
            {
                "if": {
                    "properties": {
                        "op": {
                            "enum": [
                                "set_text",
                                "transform",
                                "set_transform",
                                "set_fill",
                                "set_stroke",
                                "set_font",
                                "set_paragraph_format",
                                "edit_table_cell",
                                "delete_element",
                                "ungroup",
                                "set_picture_crop",
                                "set_picture_opacity",
                            ]
                        }
                    },
                    "additionalProperties": True,
                },
                "then": {"required": ["element_id"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "add_picture"}},
                    "additionalProperties": True,
                },
                "then": {
                    "oneOf": [
                        {"required": ["image_path"]},
                        {"required": ["data_base64"]},
                    ]
                },
            },
            {
                "if": {
                    "properties": {"op": {"const": "replace_all"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["search"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "set_fill"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["fill"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "edit_table_cell"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["row", "column"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "group"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["element_ids"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "set_picture_crop"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["src_rect"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "set_picture_opacity"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["opacity"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "set_slide_background"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["color"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "move_slide"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["from_index", "to_index"]},
            },
            {
                "if": {
                    "properties": {"op": {"const": "set_slide_size"}},
                    "additionalProperties": True,
                },
                "then": {"required": ["cx", "cy"]},
            },
        ],
    }


def _subagent_task_schema() -> dict[str, Any]:
    """Return the schema for one executable subagent task"""
    return {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "minLength": 1},
            "model": {"type": "string", "minLength": 1},
            "preset": {"type": "string", "minLength": 1},
            "role": {
                "type": "string",
                "enum": ["scout", "implementer", "verifier"],
                "description": "Controls subagent behavior and automatic model routing",
            },
            "model_route": {
                "type": "string",
                "enum": ["auto", "helper", "main"],
                "description": "Selects main/helper without naming a concrete model",
            },
            "label": {"type": "string", "minLength": 1},
            "phase": {"type": "string", "minLength": 1},
            "depends_on": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1},
                "uniqueItems": True,
            },
        },
        "required": ["prompt", "role"],
        "additionalProperties": False,
    }


def _subagent_phase_schema() -> dict[str, Any]:
    """Return the schema for one dependency-ordered subagent phase"""
    return {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1},
            "title": {"type": "string", "minLength": 1},
            "depends_on": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1},
                "uniqueItems": True,
            },
            "tasks": {
                "type": "array",
                "items": _subagent_task_schema(),
                "minItems": 1,
                "maxItems": 100,
            },
        },
        "required": ["tasks"],
        "additionalProperties": False,
    }


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": ("Run a shell command"),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "minLength": 1,
                        "pattern": r"\S",
                        "description": "Shell command",
                    },
                    "background": {
                        "type": "boolean",
                        "description": ("Run the command in the background for heavy/long tasks"),
                        "default": False,
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read",
            "description": (
                "Read a file or directory with support for images, DOCX, PPTX, CSV, TSV, Excel, and PDF"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "minLength": 1,
                        "pattern": r"\S",
                        "description": "Absolute or working-directory-relative file or directory path",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Maximum lines to read with a default of 1000",
                        "default": 1000,
                    },
                    "offset": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "One-based starting line with a default of 1",
                        "default": 1,
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": (
                "Search file contents with a regular expression or list files by include globs. "
                "Path may be a file or directory. Directories are searched recursively while automatically excluding hidden directories, dependencies, caches, "
                "build output, and other project junk"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "minLength": 1,
                        "pattern": r"\S",
                        "description": "Regular expression to find in file contents",
                    },
                    "path": {
                        "type": "string",
                        "minLength": 1,
                        "pattern": r"\S",
                        "description": "File or directory to search",
                        "default": ".",
                    },
                    "include": {
                        "oneOf": [
                            {"type": "string", "minLength": 1, "pattern": r"\S"},
                            {
                                "type": "array",
                                "minItems": 1,
                                "items": {
                                    "type": "string",
                                    "minLength": 1,
                                    "pattern": r"\S",
                                },
                            },
                        ],
                        "description": "File glob(s), such as '*.py' or 'src/**/*.ts'. This can also specify a file path",
                    },
                    "case_sensitive": {
                        "type": "boolean",
                        "description": "Match case exactly, default false",
                        "default": False,
                    },
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "description": "Maximum results, default 100",
                        "default": 100,
                    },
                },
                "anyOf": [{"required": ["pattern"]}, {"required": ["include"]}],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "patch_file",
            "description": (
                "Targeted file edits. Each patch is applied sequentially, and matching patches are written even if "
                "another patch fails. Failed patches are reported with their index and FIND/REPLACE content"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "pattern": r"\S"},
                    "patches": {
                        "type": "array",
                        "minItems": 1,
                        "description": (
                            "Each patch object MUST cover exactly one contiguous changed region. Use unchanged text "
                            "only as minimal leading or trailing context. Any unchanged line between changes, including "
                            "a blank line or setup code, requires separate patch objects. Never replace enclosing code "
                            "to combine separated edits. But do NOT split patches when you need to just replace code. "
                            "Just replace it in 1 patch, not 2 (add and delete)"
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "find": {"type": "string", "minLength": 1},
                                "replace": {"type": "string"},
                            },
                            "required": ["find", "replace"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["path", "patches"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_file",
            "description": ("Create a new file or fully overwrite an existing one"),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "pattern": r"\S"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "docx",
            "description": ("Native DOCX tool. Use help for uncommon syntax"),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["create", "edit", "inspect", "help"]},
                    "path": {"type": "string", "minLength": 1, "pattern": r"\S"},
                    "topic": {
                        "type": "string",
                        "enum": ["blocks", "runs", "edit", "options"],
                        "description": "help only.",
                        "default": "blocks",
                    },
                    "blocks": {
                        "type": "array",
                        "items": {"anyOf": [{"type": "object"}, {"type": "string"}]},
                        "description": "Strings are paragraphs",
                    },
                    "ops": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Targets use current bN ids.",
                    },
                    "target": {"description": "Block id/index or array; omit for metadata"},
                    "options": {"type": "object", "description": "Document options"},
                    "includeRaw": {
                        "type": "boolean",
                        "description": "Expensive raw OOXML inspection",
                        "default": False,
                    },
                    "includeMedia": {
                        "type": "boolean",
                        "description": "Expensive media inspection",
                        "default": False,
                    },
                    "includeMeta": {"type": "boolean", "description": "Include metadata"},
                    "overwrite": {"type": "boolean", "default": True},
                    "eastAsiaFont": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pptx",
            "description": ("Native PPTX tool. Use read/inspect for stable element ids"),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "edit", "inspect", "render", "validate", "help"],
                    },
                    "path": {"type": "string", "minLength": 1, "pattern": r"\S"},
                    "out": {"type": "string", "minLength": 1, "pattern": r"\S"},
                    "operations": {
                        "type": "array",
                        "items": _pptx_operation_schema(),
                        "minItems": 1,
                        "description": "Each operation requires op",
                    },
                    "slide": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Zero-based slide index",
                    },
                    "format": {
                        "type": "string",
                        "enum": ["svg", "png", "json"],
                        "description": "Render format",
                    },
                    "width": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "EMU for create, pixels for render",
                    },
                    "height": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Create height in EMU",
                    },
                    "atomic": {
                        "type": "boolean",
                        "description": "Atomic by default",
                        "default": True,
                    },
                    "includeXml": {
                        "type": "boolean",
                        "description": "Expensive raw OOXML inspection",
                        "default": False,
                    },
                    "fullModel": {
                        "type": "boolean",
                        "description": "Expensive complete model inspection",
                        "default": False,
                    },
                    "overwrite": {
                        "type": "boolean",
                        "description": "Overwrite by default",
                        "default": True,
                    },
                },
                "required": ["action"],
                "anyOf": [
                    {
                        "properties": {"action": {"const": "help"}},
                        "required": ["action"],
                        "additionalProperties": True,
                    },
                    {
                        "properties": {"action": {"const": "create"}},
                        "required": ["action", "path"],
                        "additionalProperties": True,
                    },
                    {
                        "properties": {"action": {"const": "edit"}},
                        "required": ["action", "path", "operations"],
                        "additionalProperties": True,
                    },
                    {
                        "properties": {"action": {"const": "inspect"}},
                        "required": ["action", "path"],
                        "additionalProperties": True,
                    },
                    {
                        "properties": {"action": {"const": "validate"}},
                        "required": ["action", "path"],
                        "additionalProperties": True,
                    },
                    {
                        "properties": {
                            "action": {"const": "render"},
                            "format": {"const": "json"},
                        },
                        "required": ["action", "path", "format"],
                        "additionalProperties": True,
                    },
                    {
                        "properties": {
                            "action": {"const": "render"},
                            "format": {"enum": ["svg", "png"]},
                        },
                        "required": ["action", "path", "format", "out"],
                        "additionalProperties": True,
                    },
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "poll",
            "description": (
                "Ask the user one or more questions with options. "
                "Set multiple=true on a step to allow multiple selections. "
                "Use up to 10 steps with up to 4 options each"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 10,
                        "items": {
                            "type": "object",
                            "properties": {
                                "question": {"type": "string", "minLength": 1},
                                "options": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "maxItems": 4,
                                },
                                "multiple": {"type": "boolean", "default": False},
                            },
                            "required": ["question", "options"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["steps"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": ("Search the web"),
            "parameters": {
                "type": "object",
                "properties": {
                    "queries": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": 5,
                        "description": "Search queries",
                    },
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "description": "Max results per query, default 5",
                        "default": 5,
                    },
                },
                "required": ["queries"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": ("Fetch content from URLs"),
            "parameters": {
                "type": "object",
                "properties": {
                    "urls": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "description": "URLs to fetch",
                    },
                    "raw": {
                        "type": "boolean",
                        "description": "Return raw HTML markup instead of extracted text",
                        "default": False,
                    },
                },
                "required": ["urls"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "image_search",
            "description": (
                "Search for images on the web. Searches and downloads images to assets/images"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "queries": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 1,
                        "maxItems": 5,
                        "description": "Search queries",
                    },
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50,
                        "description": "Max images to return per query, default 10",
                        "default": 10,
                    },
                    "size": {
                        "type": "string",
                        "enum": ["Small", "Medium", "Large", "Wallpaper"],
                        "description": "DuckDuckGo image size filter",
                    },
                    "type": {
                        "type": "string",
                        "enum": ["photo", "clipart", "gif", "transparent", "line"],
                        "description": "DuckDuckGo image type filter",
                    },
                },
                "required": ["queries"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "expand_tool_result",
            "description": (
                "Returns the full text of a previously truncated tool output. "
                "Use when you see the marker "
                '\'expand via call expand_tool_result {"id": "..."}\' '
                "in a result and need the full text"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Identifier from the truncation marker",
                    },
                },
                "required": ["id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory",
            "description": (
                "Manage persistent memory. For write, name, body, and type are required. "
                "For read and delete, name is required"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["write", "list", "read", "delete"],
                    },
                    "name": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Short memory file name",
                    },
                    "body": {
                        "type": "string",
                        "minLength": 1,
                        "description": "The fact content",
                    },
                    "type": {
                        "type": "string",
                        "enum": ["user", "feedback", "project", "reference"],
                        "description": "Memory type",
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["project", "global"],
                        "description": (
                            "project (default) — memory of the current project. "
                            "global — cross-project fact (about the user/general preferences), visible in all projects"
                        ),
                    },
                },
                "required": ["action"],
                "allOf": [
                    {
                        "if": {"properties": {"action": {"const": "write"}}},
                        "then": {"required": ["name", "body", "type"]},
                    },
                    {
                        "if": {
                            "properties": {
                                "action": {"enum": ["read", "delete"]},
                            }
                        },
                        "then": {"required": ["name"]},
                    },
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "subagent",
            "description": (
                "Delegate work to subagents with separate context. "
                "One subagent (`prompt`): sizable recon (not 1-2 files) or a "
                "plan-ready simple task for a cheaper model. "
                "Big splittable work (`phases`): independent slices in `tasks[]`, "
                "ordered with `depends_on`. Send all known stages in one call. "
                "A scout-only call is allowed when findings determine decomposition. "
                "Give every task a `phase` (stage name) and a `label` (1-2 words). "
                "Load the `subagents` skill before delegating."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Run label shown in the final result.",
                    },
                    "goal": {"type": "string", "description": "Alias for name / high-level goal."},
                    "isolate": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Environment isolation for ALL subagents in this run. Default false: "
                            "subagents write DIRECTLY into the shared working directory — so you MUST "
                            "split the work into INDEPENDENT slices (each subagent owns distinct "
                            "files; no two touch the same path). Set true to give each subagent an "
                            "isolated git worktree on its own branch (you merge results manually) — "
                            "use this when tasks would otherwise conflict on the same files."
                        ),
                    },
                    "prompt": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Single-subagent task prompt",
                    },
                    "model": {
                        "type": "string",
                        "description": "Model override (display_name or model_id).",
                    },
                    "preset": {
                        "type": "string",
                        "description": "Preset name from .data/agents/ (manage via /agents).",
                    },
                    "role": _subagent_task_schema()["properties"]["role"],
                    "model_route": _subagent_task_schema()["properties"]["model_route"],
                    "label": {
                        "type": "string",
                        "description": "Required 1-2 word name of WHAT this subagent does (e.g. 'Auth API', 'Landing')",
                    },
                    "phase": {"type": "string", "description": "Display phase name"},
                    "depends_on": {
                        "type": "array",
                        "items": {"type": "integer", "minimum": 1},
                        "uniqueItems": True,
                        "description": "1-based task indices that must finish before this task",
                    },
                    "tasks": {
                        "type": "array",
                        "description": "Parallel subagent tasks that each require a prompt",
                        "items": _subagent_task_schema(),
                        "minItems": 1,
                        "maxItems": 100,
                    },
                    "phases": {
                        "type": "array",
                        "description": (
                            "Dependency-ordered phases run sequentially in one call. Each phase "
                            "contains parallel tasks"
                        ),
                        "items": _subagent_phase_schema(),
                        "minItems": 1,
                    },
                },
                "oneOf": [
                    {"required": ["prompt", "role"]},
                    {"required": ["tasks"]},
                    {"required": ["phases"]},
                ],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "skill",
            "description": "Load a skill",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "minLength": 1,
                        "pattern": r"^\S(?:.*\S)?$",
                    }
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lsp_references",
            "description": ("Find all references to a symbol via LSP"),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "line": {"type": "integer"},
                    "character": {"type": "integer"},
                },
                "required": ["path", "line", "character"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "plan",
            "description": (
                "Use only when the task is genuinely multi-step. For unfamiliar code, inspect first "
                "and base the plan on evidence. Do not create a plan for a simple task. Each step "
                "should state what will change and how it will be done, including exact paths when "
                "known. Do not force a fixed number of steps; use only as many as the task needs."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "update", "add_step", "remove_step"],
                    },
                    "goal": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Single line — the goal of the entire task (for create)",
                    },
                    "steps": {
                        "type": "array",
                        "minItems": 3,
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {
                                    "type": "string",
                                    "description": "Concrete step",
                                },
                                "status": {"type": "string", "enum": ["pending", "in_progress", "done", "skipped"]},
                            },
                            "required": ["title"],
                            "additionalProperties": False,
                        },
                        "description": "Full list of concrete outcome-level steps for create",
                    },
                    "index": {
                        "oneOf": [
                            {"type": "integer", "minimum": 1},
                            {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 1},
                        ],
                        "description": "1-based step index/list for update. Single index also selects remove_step position",
                    },
                    "title": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Step title: for add_step or finding a step in update",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["pending", "in_progress", "done", "skipped"],
                        "description": "New step status (for update/add_step)",
                    },
                    "updates": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "index": {"type": "integer", "minimum": 1, "description": "1-based step index"},
                                "title": {"type": "string", "minLength": 1, "description": "Step title"},
                                "status": {
                                    "type": "string",
                                    "enum": ["pending", "in_progress", "done", "skipped"],
                                    "description": "New status",
                                },
                            },
                            "required": ["status"],
                            "anyOf": [{"required": ["index"]}, {"required": ["title"]}],
                            "additionalProperties": False,
                        },
                        "description": "List of changes for batch update",
                    },
                },
                "required": ["action"],
                "allOf": [
                    {
                        "if": {"properties": {"action": {"const": "create"}}},
                        "then": {"required": ["goal", "steps"]},
                    },
                    {
                        "if": {"properties": {"action": {"const": "update"}}},
                        "then": {"anyOf": [{"required": ["status"]}, {"required": ["updates"]}]},
                    },
                    {
                        "if": {"properties": {"action": {"const": "add_step"}}},
                        "then": {
                            "required": ["title"],
                            "properties": {"index": {"type": "integer", "minimum": 1}},
                        },
                    },
                    {
                        "if": {"properties": {"action": {"const": "remove_step"}}},
                        "then": {
                            "required": ["index"],
                            "properties": {"index": {"type": "integer", "minimum": 1}},
                        },
                    },
                ],
            },
        },
    },
]


def _walk_schema_nodes(node: Any) -> Iterator[dict]:
    """Обходит все dict-узлы JSON-схемы (properties/items/anyOf/...)."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk_schema_nodes(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_schema_nodes(item)


def _harden_additional_properties() -> None:
    """Add additionalProperties false to declared object schemas"""
    for schema in TOOL_SCHEMAS:
        params = schema.get("function", {}).get("parameters")

        if not isinstance(params, dict):
            continue

        for node in _walk_schema_nodes(params):
            if isinstance(node.get("properties"), dict) and "additionalProperties" not in node:
                node["additionalProperties"] = False

        if schema.get("function", {}).get("name") != "plan":
            continue

        for condition in params["allOf"]:
            condition["if"].pop("additionalProperties", None)


_harden_additional_properties()


def _strict_tools_enabled() -> bool:
    try:
        from config.settings import get

        return bool(get("tools_strict", True))
    except Exception:
        return True


def _is_strict_compatible(params: dict) -> bool:
    """Strict-режим требует, чтобы каждый object объявлял свои properties.

    Схемы со free-form объектами (docx ops) в strict
    выразить нельзя — такие инструменты остаются нестрогими.
    """
    for node in _walk_schema_nodes(params):
        props = node.get("properties")
        if node.get("type") == "object" and not (isinstance(props, dict) and props):
            return False
    return True


def _make_nullable(prop: dict) -> None:
    t = prop.get("type")
    if isinstance(t, str):
        prop["type"] = [t, "null"]
    elif isinstance(t, list) and "null" not in t:
        prop["type"] = [*t, "null"]
    if isinstance(prop.get("enum"), list) and None not in prop["enum"]:
        prop["enum"] = [*prop["enum"], None]
    branches = prop.get("anyOf") or prop.get("oneOf")
    if isinstance(branches, list):
        prop.pop("oneOf", None)
        prop["anyOf"] = [*branches, {"type": "null"}]


def _to_strict_params(params: dict) -> dict:
    """Приводит parameters к требованиям Structured Outputs.

    Все свойства попадают в required, бывшие опциональными становятся
    nullable-union'ами, каждый object получает additionalProperties: false,
    oneOf заменяется на поддерживаемый anyOf.
    """
    schema = copy.deepcopy(params)
    for node in _walk_schema_nodes(schema):
        if not node:
            node["type"] = "string"

        branches = node.get("anyOf") or node.get("oneOf")
        object_constraint_branches = isinstance(branches, list) and all(
            isinstance(branch, dict)
            and "type" not in branch
            and ("required" in branch or "properties" in branch)
            for branch in branches
        )
        if object_constraint_branches:
            node.pop("anyOf", None)
            node.pop("oneOf", None)
        elif "oneOf" in node:
            node["anyOf"] = node.pop("oneOf")

        node.pop("allOf", None)
        node.pop("uniqueItems", None)
        node.pop("default", None)
        props = node.get("properties")
        # Nullable-union'ы уже имеют type: ["object", "null"] — это всё ещё
        # object-узел и его properties тоже требуют полного required.
        node_type = node.get("type")
        is_object = node_type == "object" or (isinstance(node_type, list) and "object" in node_type)
        if is_object and isinstance(props, dict) and props:
            required = [r for r in node.get("required", []) if r in props]
            for name, prop in props.items():
                if name not in required:
                    _make_nullable(prop)
            node["required"] = sorted({*required, *props})
            node["additionalProperties"] = False
    return schema


def _to_strict_tool(tool: dict[str, Any]) -> dict[str, Any]:
    params = tool["function"].get("parameters")
    if not isinstance(params, dict) or not _is_strict_compatible(params):
        return tool
    out = copy.deepcopy(tool)
    out["function"]["parameters"] = _to_strict_params(params)
    out["function"]["strict"] = True
    return out


# Cache for get_tool_schemas. Key — (mode, mcp_signature), where mcp_signature is
# a tuple of MCP tool names. Invalidated whenever the MCP set changes.
_SCHEMAS_CACHE: dict[tuple, list[dict[str, Any]]] = {}
_SCHEMAS_LOCK = threading.RLock()
_SCHEMAS_GENERATION = 0


def _mcp_signature() -> tuple:
    try:
        from apis.mcp_client import get_mcp_tool_schemas

        return tuple(sorted(s.get("function", {}).get("name", "") for s in get_mcp_tool_schemas()))
    except Exception:
        return ()


def get_tool_schemas(mode: str = "agent") -> list[dict[str, Any]]:
    """Returns JSON schemas for tools matching the given mode.

    plan/planning → read-only tools + plan
    swarm         → planning tools + shell + subagent
    agent         → all base tools + MCP + plan
    """
    strict_on = _strict_tools_enabled()
    restricted_mode = mode in ("plan", "planning", "swarm", "auto")
    mcp_sig = () if restricted_mode else _mcp_signature()
    from tools.runtime.registry import get_disabled_tools

    disabled = frozenset(get_disabled_tools())
    from config.settings import memory_enabled

    memory_on = memory_enabled()
    cache_key = (mode, mcp_sig, disabled, memory_on, strict_on)
    with _SCHEMAS_LOCK:
        cached = _SCHEMAS_CACHE.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached)
        generation = _SCHEMAS_GENERATION

    if restricted_mode:
        allowed = (_SWARM_TOOL_NAMES if mode in ("swarm", "auto") else _PLANNING_TOOL_NAMES) | {
            "plan"
        }
        base = []
        for schema in TOOL_SCHEMAS:
            if (
                schema["function"]["name"] not in allowed
                or schema["function"]["name"] in disabled
                or (schema["function"]["name"] == "memory" and not memory_on)
            ):
                continue
            if schema["function"]["name"] == "memory":
                schema = copy.deepcopy(schema)
                action = schema["function"]["parameters"]["properties"]["action"]
                action["enum"] = ["list", "read"]
            base.append(schema)
    else:
        base = [
            s
            for s in TOOL_SCHEMAS
            if s["function"]["name"] not in disabled
            and (s["function"]["name"] != "memory" or memory_on)
        ]
        try:
            from apis.mcp_client import get_mcp_tool_schemas

            base.extend(
                schema
                for schema in get_mcp_tool_schemas()
                if schema.get("function", {}).get("name") not in disabled
            )
        except Exception:
            pass
    if strict_on:
        builtin_names = {s["function"]["name"] for s in TOOL_SCHEMAS}
        base = [
            _to_strict_tool(s)
            if s.get("function", {}).get("name") in builtin_names
            and isinstance(s.get("function", {}).get("parameters"), dict)
            else s
            for s in base
        ]
    with _SCHEMAS_LOCK:
        # If an invalidation happened while the schemas were being built, do
        # not put a stale MCP snapshot back into the freshly cleared cache.
        if generation != _SCHEMAS_GENERATION:
            return copy.deepcopy(base)
        # Another thread may have populated the same key while we were
        # building it. Reuse that snapshot instead of replacing it.
        cached = _SCHEMAS_CACHE.setdefault(cache_key, base)
        return copy.deepcopy(cached)


def invalidate_schemas_cache() -> None:
    """Resets the get_tool_schemas cache. Called when MCP servers change."""
    global _SCHEMAS_GENERATION
    with _SCHEMAS_LOCK:
        _SCHEMAS_GENERATION += 1
        _SCHEMAS_CACHE.clear()
