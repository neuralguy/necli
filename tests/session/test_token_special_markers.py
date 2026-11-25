import pytest
import tiktoken

from necli.infrastructure.session.token_counter import LocalTokenCounter


@pytest.mark.parametrize(
    ("model", "encoding_name"),
    [("glm-5.3", "o200k_base"), ("claude-opus", "cl100k_base")],
)
@pytest.mark.parametrize("length", [100, 8_000, 8_001, 16_000])
@pytest.mark.parametrize("marker", ["<|endoftext|>", "<|endofprompt|>"])
def test_special_markers_are_counted_as_ordinary_text(model, encoding_name, length, marker):
    """Count literal special markers in exact and sampled text without raising"""
    text = f"Token counter source: {marker} "
    text += "a" * (length - len(text))
    encoding = tiktoken.get_encoding(encoding_name=encoding_name)

    if length > 8_000:
        sample_count = len(encoding.encode_ordinary(text=text[:8_000]))
        expected = max(1, int(sample_count / 8_000 * length))
    else:
        expected = len(encoding.encode_ordinary(text=text))

    counter = LocalTokenCounter()

    assert counter.count(text=text, model=model) == expected
    assert counter.count(text=text, model=model) == expected
