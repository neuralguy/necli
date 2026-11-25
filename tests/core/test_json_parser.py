from necli.core.json_parser import extract_json, loads_lenient


def test_extract_json_from_prefixed_text() -> None:
    assert extract_json('prefix {"ok": true}') == {"ok": True}


def test_loads_lenient_accepts_invalid_escape() -> None:
    assert loads_lenient('{"value":"bad\\q"}') == {"value": "badq"}
