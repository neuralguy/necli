from necli.infrastructure.session import tokens


def test_default_token_counter_without_optional_tiktoken(monkeypatch):
    monkeypatch.setattr(tokens, "tiktoken", None)
    for model in ("gpt-6", "claude-opus", "some-custom-model", "gemini-3"):
        assert tokens.count_tokens(text="Hello, привет, world!", model=model) > 0
    assert tokens.count_tokens(text="", model="gpt-6") == 0


def test_exact_token_cache_is_separated_by_encoding(monkeypatch):
    class Encoding:
        def __init__(self, width):
            self.width = width

        def encode_ordinary(self, text):
            return [self.width] * (len(text) * self.width)

    monkeypatch.setattr(tokens, "tiktoken", object())
    monkeypatch.setattr(
        tokens,
        "_get_encoding",
        lambda encoding_name: Encoding(1 if encoding_name == "o200k_base" else 2),
    )
    tokens._exact_char_cache.clear()
    assert tokens.count_tokens(text="same text", model="gpt-6") == 9
    assert tokens.count_tokens(text="same text", model="claude-opus") == 18
