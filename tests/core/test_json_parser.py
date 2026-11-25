from necli.core.json_parser import extract_json, loads_lenient


def test_parser_behavior() -> None:
    """Check parser behavior"""
    assert extract_json('prefix {"ok": true}') == {"ok": True}
    assert loads_lenient('{"value":"bad\\q"}') == {"value": "badq"}
