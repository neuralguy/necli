"""Define and parse the strict insights analysis response

Objects:
    ANALYSIS_SCHEMA: Describe the complete structured response requested from the analysis model

Functions:
    parse_analysis: Validate a model response as a JSON object
    _strict_str: Build a strict string schema
    _strict_int: Build a strict integer schema
    _strict_obj: Build a strict object schema with required properties
    _strict_arr: Build a strict array schema
"""

from __future__ import annotations

from agent.json_parser import extract_json


def parse_analysis(raw: str) -> dict:
    """Parse a model response and require a JSON object"""
    data = extract_json(text=raw)

    if not isinstance(data, dict):
        raise ValueError("model response must contain a JSON object")

    return data


def _strict_str() -> dict:
    """Build a strict string schema"""
    return {"type": "string"}


def _strict_int() -> dict:
    """Build a strict integer schema"""
    return {"type": "integer"}


def _strict_obj(properties: dict) -> dict:
    """Build a strict object schema with required properties"""
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _strict_arr(items: dict) -> dict:
    """Build a strict array schema"""
    return {"type": "array", "items": items}


ANALYSIS_SCHEMA = _strict_obj(
    properties={
        "headline": _strict_str(),
        "glance": _strict_obj(
            properties={
                "working": _strict_str(),
                "hindering": _strict_str(),
                "quick_wins": _strict_str(),
                "ambitious": _strict_str(),
            }
        ),
        "user_profile": _strict_str(),
        "project_areas": _strict_arr(
            items=_strict_obj(
                properties={
                    "name": _strict_str(),
                    "sessions": _strict_str(),
                    "desc": _strict_str(),
                }
            )
        ),
        "intents": _strict_arr(
            items=_strict_obj(properties={"label": _strict_str(), "count": _strict_int()})
        ),
        "session_types": _strict_arr(
            items=_strict_obj(properties={"label": _strict_str(), "count": _strict_int()})
        ),
        "big_wins": _strict_arr(
            items=_strict_obj(properties={"title": _strict_str(), "desc": _strict_str()})
        ),
        "friction": _strict_arr(
            items=_strict_obj(
                properties={
                    "title": _strict_str(),
                    "desc": _strict_str(),
                    "examples": _strict_arr(items=_strict_str()),
                }
            )
        ),
        "satisfaction": _strict_arr(
            items=_strict_obj(properties={"label": _strict_str(), "count": _strict_int()})
        ),
        "features_to_try": _strict_arr(
            items=_strict_obj(
                properties={
                    "title": _strict_str(),
                    "oneliner": _strict_str(),
                    "why": _strict_str(),
                    "example": _strict_str(),
                }
            )
        ),
        "usage_patterns": _strict_arr(
            items=_strict_obj(
                properties={
                    "title": _strict_str(),
                    "summary": _strict_str(),
                    "detail": _strict_str(),
                    "prompt": _strict_str(),
                }
            )
        ),
        "horizon": _strict_arr(
            items=_strict_obj(
                properties={
                    "title": _strict_str(),
                    "possible": _strict_str(),
                    "tip": _strict_str(),
                    "prompt": _strict_str(),
                }
            )
        ),
        "agents_md": _strict_arr(
            items=_strict_obj(properties={"text": _strict_str(), "why": _strict_str()})
        ),
        "fun_ending": _strict_obj(properties={"headline": _strict_str(), "detail": _strict_str()}),
    }
)
