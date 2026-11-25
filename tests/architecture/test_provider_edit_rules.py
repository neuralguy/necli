from necli.core.models.providers import (
    ProviderCapabilities,
    ProviderCommand,
    ProviderDescriptor,
    ProviderTemplate,
    ProviderView,
)
from necli.interfaces.telegram.providers import _is_unspecified_input


def test_headless_api_key_override_is_limited_to_api_key_auth():
    assert ProviderCapabilities(auth_kind="api_key").accepts_api_key_override
    assert not ProviderCapabilities(auth_kind="oauth").accepts_api_key_override
    assert not ProviderCapabilities(auth_kind="none").accepts_api_key_override


def test_usage_refresh_requires_authenticated_oauth_provider():
    def view(kind, connected):
        return ProviderView(
            descriptor=ProviderDescriptor(
                id="p", name="P", capabilities=ProviderCapabilities(auth_kind=kind)
            ),
            enabled=True,
            base_url="",
            models=(),
            default_model="",
            streaming=True,
            prompt_cache=False,
            prompt_cache_default=False,
            authenticated=connected,
            status="",
        )

    assert view("oauth", True).can_refresh_authenticated_usage
    assert not view("oauth", False).can_refresh_authenticated_usage
    assert not view("api_key", True).can_refresh_authenticated_usage


def test_template_protocol_change_compares_existing_configuration():
    template = ProviderTemplate(id="t", name="T", provider_type="t", api_format="responses")
    assert template.changes_format_from({"api_format": "chat_completions"})
    assert not template.changes_format_from({"api_format": "responses"})
    assert template.changes_format_from({})


def test_removal_guard_only_matches_the_active_provider():
    removal = ProviderCommand(provider_id="selected", action="remove")
    assert removal.deletes_active_provider(active_provider_id="selected")
    assert not removal.deletes_active_provider(active_provider_id="other")
    assert not ProviderCommand(provider_id="selected", action="update").deletes_active_provider(
        active_provider_id="selected"
    )


def test_telegram_unspecified_input_recognizes_keep_current_sentinels():
    assert _is_unspecified_input("")
    assert _is_unspecified_input("-")
    assert not _is_unspecified_input(" oauth ")
    assert not _is_unspecified_input("api_key")
