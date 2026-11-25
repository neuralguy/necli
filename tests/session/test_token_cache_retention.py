from necli.infrastructure.session import tokens


class Encoding:
    """Count sample characters without loading a production BPE table"""

    def encode_ordinary(self, *, text):
        """Return one sample token per character"""
        return list(text)


def test_token_caches_remain_bounded_for_short_and_long_text(*, monkeypatch):
    """Bound both exact keys and sampled ratios across distinct conversations"""
    monkeypatch.setattr(target=tokens, name="_exact_char_cache", value={})
    monkeypatch.setattr(target=tokens, name="_encoding_char_cache", value={})
    monkeypatch.setattr(target=tokens, name="_get_encoding", value=lambda **kwargs: Encoding())

    for index in range(1200):
        text = f"message {index}"
        assert tokens._count_tiktoken(text=text, encoding_name="test") == len(text)

    assert len(tokens._exact_char_cache) <= 512

    for index in range(1200):
        text = f"{index}" + "x" * 9000
        assert tokens._count_tiktoken(text=text, encoding_name="test") == len(text)

    assert len(tokens._exact_char_cache) <= 512
    assert len(tokens._encoding_char_cache) <= 512
