import json

import pytest

from necli.infrastructure.providers.config import ApiConfiguration


@pytest.mark.parametrize("amount, expected", [(0.25, 0.75), (1.0, 0.0), (2.0, 0.0)])
def test_spend_persists_debited_balance_clamped_to_zero(tmp_path, amount, expected):
    """Keep persisted balances nonnegative when debiting credentials"""
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    configuration.set_api_credentials(
        provider_id="test", credentials=[{"key": "secret", "balance": 1.0}]
    )

    assert configuration.spend_api_credential(
        provider_id="test", key="secret", amount=amount
    ) == expected

    reloaded = ApiConfiguration(file=configuration.file)
    assert reloaded.get_provider_balance(provider_id="test") == expected
    assert reloaded.spend_api_credential(
        provider_id="test", key="secret", amount=2.0
    ) == 0.0
    assert ApiConfiguration(file=configuration.file).get_provider_balance(provider_id="test") == 0.0


def test_manual_negative_balance_is_clamped_and_zero_dropped(tmp_path):
    """Clamp manually assigned negative balances before saving"""
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    configuration.set_api_credentials(provider_id="test", credentials=[{"key": "secret"}])
    configuration.set_api_credential_balance(provider_id="test", index=0, balance=-1.0)

    assert configuration.get_provider_balance(provider_id="test") == 0.0
    assert "balance" not in json.loads(configuration.file.read_text(encoding="utf-8"))["keys"]["test"][0]


def test_negative_balance_on_load_is_normalized_to_zero(tmp_path):
    """Normalize negative balances already present in persisted configuration"""
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    configuration.set_api_credentials(provider_id="test", credentials=[{"key": "secret"}])
    data = configuration._load_apis()
    data["keys"]["test"][0]["balance"] = -3.0
    configuration._save_apis(data=data)

    reloaded = ApiConfiguration(file=configuration.file)
    assert reloaded.get_api_credentials(provider_id="test")[0]["balance"] == 0.0
    assert reloaded.get_provider_balance(provider_id="test") == 0.0
