from __future__ import annotations

from dataclasses import dataclass, field

from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT


@dataclass(frozen=True)
class ApiModelInfo:
    """Описание одной модели у провайдера."""

    id: str  # model id для API (e.g. "gpt-4o")
    display_name: str  # имя для UI (e.g. "GPT-4o")
    context_window: int = DEFAULT_CONTEXT_LIMIT
    input_price: float = 0.0  # per 1M tokens
    output_price: float = 0.0  # per 1M tokens


SUPPORTED_API_FORMATS = ("openai", "anthropic")
API_FORMAT_WIRING: dict[str, dict[str, str]] = {
    "openai": {"type": "openai_compatible", "base_url": ""},
    "anthropic": {"type": "anthropic", "base_url": "https://api.anthropic.com"},
}


@dataclass
class ApiProviderDefinition:
    """Полное описание API-провайдера из JSON."""

    id: str
    name: str
    type: str  # "openai_compatible" | "anthropic"; system: "chatgpt" | "router"
    base_url: str  # e.g. "https://api.openai.com/v1"
    api_format: str = "openai"  # canonical: "openai" | "anthropic"
    models: list[ApiModelInfo] = field(default_factory=list)
    default_model: str = ""
    default_headers: dict[str, str] = field(default_factory=dict)
    requires_auth: bool = True
    auth_header: str = "Authorization"
    auth_prefix: str = "Bearer"
    max_retries: int = 3
    timeout: int = 120
    proxy: str = ""
    extra: dict = field(default_factory=dict)
    enabled: bool = True
    streaming: bool = True

    def get_model_info(self, model_id: str) -> ApiModelInfo | None:
        """Find one model by model id or display name."""

        for m in self.models:
            if m.id == model_id or m.display_name == model_id:
                return m

        return None
