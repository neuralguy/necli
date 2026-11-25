from necli.core.models.usage import cache_read_part, usage_parts


def test_usage_parts_extracts_and_completes_totals() -> None:
    """Checks token extraction and total-based completion"""
    assert usage_parts({"total_tokens": "13", "output_tokens": "4"}) == (9, 4)


def test_cache_read_part_extracts_provider_fields() -> None:
    """Checks recognized cache-read token fields"""
    assert cache_read_part(usage={"cache_read_input_tokens": "6"}) == 6
    assert cache_read_part(usage={"cache_read_tokens": "6"}) == 6
