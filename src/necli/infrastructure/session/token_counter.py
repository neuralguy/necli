from necli.infrastructure.session.tokens import count_tokens


class LocalTokenCounter:
    """Count text with the existing model-aware tokenizer"""

    def count(self, *, text: str, model: str = "") -> int:
        """Return the local token estimate for a model"""
        return count_tokens(text=text, model=model)
