import asyncio
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from necli.bootstrap.providers import create_provider_services
from necli.core.models.provider_definitions import ApiProviderDefinition
from necli.core.models.providers import ProviderCommand
from necli.infrastructure.providers.chatgpt import auth, usage
from necli.infrastructure.providers.config import ApiConfiguration
from necli.interfaces.cli.commands.definitions import interactive
from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.commands.menus import api


@pytest.fixture
def credentials(tmp_path, monkeypatch):
    """Keep all account credentials outside the real runtime home"""
    path = tmp_path / "auth.json"
    monkeypatch.setattr(target=auth.paths, name="CHATGPT_AUTH_FILE", value=path)
    return path


def test_legacy_account_migration_and_independent_refresh(credentials, monkeypatch):
    """Migrate existing credentials and refresh only the selected new account"""
    legacy = {"access_token": "old", "refresh_token": "old-refresh", "expires_at": time.time() + 3600}
    credentials.write_text(data=json.dumps(obj=legacy), encoding="utf-8")
    assert auth.load_chatgpt_auth(provider_id="chatgpt") == legacy
    assert auth.load_chatgpt_auth(provider_id="chatgpt-2") is None
    auth.save_chatgpt_auth(data={"access_token": "second", "refresh_token": "second-refresh", "expires_at": 0}, provider_id="chatgpt-2")

    async def token_request(data):
        """Check that token rotation uses the selected account refresh token"""
        assert data["refresh_token"] == "second-refresh"
        return {"access_token": "rotated", "refresh_token": "rotated-refresh"}

    monkeypatch.setattr(target=auth, name="_token_request", value=token_request)
    assert asyncio.run(main=auth.get_chatgpt_access(provider_id="chatgpt-2"))[0] == "rotated"
    assert auth.load_chatgpt_auth(provider_id="chatgpt") == legacy
    assert set(json.loads(s=credentials.read_text(encoding="utf-8"))["accounts"]) == {"chatgpt", "chatgpt-2"}
    assert credentials.stat().st_mode & 0o777 == 0o600
    assert auth.clear_chatgpt_auth(provider_id="chatgpt-2")
    assert auth.load_chatgpt_auth(provider_id="chatgpt") == legacy


@pytest.mark.parametrize("stored", [{"accounts": []}, {"accounts": {"bad": "token"}}])
def test_invalid_account_storage_is_not_overwritten(credentials, stored):
    """Reject malformed account maps before mutating any saved credentials"""
    original = json.dumps(obj=stored)
    credentials.write_text(data=original, encoding="utf-8")

    with pytest.raises(expected_exception=auth.ChatGPTAuthError):
        auth.save_chatgpt_auth(data={"access_token": "new"}, provider_id="new")

    assert credentials.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_accounts_survive_reload_and_use_distinct_http_credentials(credentials, tmp_path, monkeypatch):
    """Exercise discovery, request headers, usage, persistence and disconnect across accounts"""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            """Serve requests and limits while recording the actual HTTP identity"""
            token = self.headers["Authorization"]
            requests.append((self.path, token, self.headers.get("ChatGPT-Account-Id")))
            payload = {"ok": True}

            if self.path == "/usage":
                used = 20

                if token == "Bearer second":
                    used = 70

                payload = {"rate_limit": {"primary_window": {"limit_window_seconds": 604800, "used_percent": used}}}

            body = json.dumps(obj=payload).encode()
            self.send_response(code=200)
            self.send_header(keyword="Content-Type", value="application/json")
            self.send_header(keyword="Content-Length", value=str(object=len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            """Suppress the HTTP server's default stderr output"""
            return None

    server = ThreadingHTTPServer(server_address=("127.0.0.1", 0), RequestHandlerClass=Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(target=usage, name="CHATGPT_USAGE_URL", value=f"{base_url}/usage")
    settings = SimpleNamespace(get=lambda **kwargs: kwargs.get("default"))
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    bundle = create_provider_services(configuration=configuration, settings=settings, definitions_directory=tmp_path / "definitions")

    try:
        for provider_id, token in (("chatgpt", "first"), ("chatgpt-2", "second")):
            auth.save_chatgpt_auth(data={"access_token": token, "refresh_token": f"{token}-refresh", "account_id": token, "expires_at": time.time() + 3600}, provider_id=provider_id)
            usage.clear_chatgpt_usage_cache(provider_id=provider_id)
            bundle.providers.execute(command=ProviderCommand(provider_id=provider_id, action="template_create", values={"template_id": "chatgpt", "base_url": base_url, "name": token}))
            bundle.providers.sync_models(provider_id=provider_id, replace=True)
            provider = bundle.registry.get_provider(provider_id=provider_id, model_id="gpt-6-luna")

            async with httpx.AsyncClient() as client:
                response = await client.get(url=f"{base_url}/transport", headers=await provider._headers())
                response.raise_for_status()

        received = []
        unsubscribe = bundle.providers.subscribe_usage(provider_id="chatgpt", listener=received.append)
        first = await bundle.providers.refresh_usage(provider_id="chatgpt", force=True)
        second = await bundle.providers.refresh_usage(provider_id="chatgpt-2", force=True)
        unsubscribe()
        assert first.values["used_percent"] == 20
        assert second.values["used_percent"] == 70
        assert [item.provider_id for item in received] == ["chatgpt"]
        reloaded = create_provider_services(configuration=ApiConfiguration(file=tmp_path / "apis.json"), settings=settings, definitions_directory=tmp_path / "definitions")
        assert [(item.descriptor.id, item.authenticated, len(item.models)) for item in reloaded.providers.list_providers()] == [("chatgpt", True, 4), ("chatgpt-2", True, 4)]

        for provider_id in ("chatgpt", "chatgpt-2"):
            assert [item.model_id for item in reloaded.providers.get_provider(provider_id=provider_id).models] == [
                "gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.2-astra"
            ]

        assert not reloaded.providers.disconnect(provider_id="chatgpt").authenticated
        assert reloaded.providers.get_auth_flow(provider_id="chatgpt-2").authenticated
        assert reloaded.providers.usage(provider_id="chatgpt-2").values["used_percent"] == 70
        assert [path for path, _, _ in requests] == ["/transport", "/transport", "/usage", "/usage"]
        assert {token for _, token, _ in requests} == {"Bearer first", "Bearer second"}
        assert all(token == f"Bearer {account}" for _, token, account in requests)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.asyncio
@pytest.mark.parametrize("active_api", ["chatgpt", "chatgpt-2"])
@pytest.mark.parametrize("confirmed", [True, False])
async def test_menu_account_deletion_persists_and_preserves_other_accounts(credentials, tmp_path, monkeypatch, active_api, confirmed):
    """Delete only the confirmed account through the menu and persist the remaining selection"""
    state = {"active_api": active_api, "active_api_model": "shared"}
    settings = Mock()
    settings.get.side_effect = lambda *, key, default=None: state.get(key, default)
    settings.set_value.side_effect = lambda *, key, value: state.update({key: value})
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    bundle = create_provider_services(configuration=configuration, settings=settings, definitions_directory=tmp_path / "definitions")

    for provider_id in ("chatgpt", "chatgpt-2"):
        bundle.providers.execute(command=ProviderCommand(provider_id=provider_id, action="template_create", values={"template_id": "chatgpt"}))
        bundle.providers.execute(command=ProviderCommand(provider_id=provider_id, action="model_add", values={"model_id": "shared", "display_name": "Shared"}))
        auth.save_chatgpt_auth(data={"access_token": provider_id, "refresh_token": provider_id}, provider_id=provider_id)

    monkeypatch.setattr(target=usage, name="_snapshots", value={"chatgpt": {"used_percent": 10}, "chatgpt-2": {"used_percent": 20}})
    choices = iter([4, None])

    async def select(**kwargs):
        """Choose account deletion and leave the menu after cancellation"""
        return next(choices)

    async def confirm(**kwargs):
        """Provide the requested deletion confirmation at the terminal boundary"""
        return confirmed

    monkeypatch.setattr(target=api, name="card_menu", value=select)
    monkeypatch.setattr(target=api, name="confirm_delete", value=confirm)
    runtime = Mock()
    services = SimpleNamespace(providers=bundle.providers, settings=settings, runtime=runtime)
    ui = SimpleNamespace(settings=SimpleNamespace(get=lambda *, key: " | "))
    result = await api._api_provider_detail(provider=bundle.providers.get_provider(provider_id="chatgpt"), active_api=active_api, services=services, shell=Mock(), ui=ui)
    reloaded = create_provider_services(configuration=ApiConfiguration(file=configuration.file), settings=settings, definitions_directory=tmp_path / "definitions")
    assert reloaded.providers.get_auth_flow(provider_id="chatgpt-2").authenticated is True
    assert [model.model_id for model in reloaded.providers.get_provider(provider_id="chatgpt-2").models] == ["shared"]
    assert reloaded.providers.usage(provider_id="chatgpt-2").values == {"used_percent": 20}

    if confirmed:
        assert [item.descriptor.id for item in reloaded.providers.list_providers()] == ["chatgpt-2"]
        assert auth.load_chatgpt_auth(provider_id="chatgpt") is None
        assert usage.get_cached_chatgpt_usage(provider_id="chatgpt") is None
    else:
        assert [item.descriptor.id for item in reloaded.providers.list_providers()] == ["chatgpt", "chatgpt-2"]
        assert reloaded.providers.get_auth_flow(provider_id="chatgpt").authenticated is True
        assert reloaded.providers.usage(provider_id="chatgpt").values == {"used_percent": 10}

    if confirmed and active_api == "chatgpt":
        assert result.switch_api == ""
        assert state == {"active_api": "", "active_api_model": ""}
        runtime.invalidate_model.assert_called_once_with()
    else:
        assert result is None
        assert state == {"active_api": active_api, "active_api_model": "shared"}
        runtime.invalidate_model.assert_not_called()


@pytest.mark.asyncio
async def test_menu_login_and_model_selection_keep_accounts_independent(credentials, tmp_path, monkeypatch):
    """Add accounts through the real menu flow and select identical models independently"""
    state = {"active_api": "chatgpt", "active_api_model": "shared"}
    settings = Mock()
    settings.get.side_effect = lambda *, key, default=None: state.get(key, default)
    settings.set_value.side_effect = lambda *, key, value: state.update({key: value})
    bundle = create_provider_services(configuration=ApiConfiguration(file=tmp_path / "apis.json"), settings=settings, definitions_directory=tmp_path / "definitions")
    plugin = bundle.plugins.get(definition=ApiProviderDefinition(id="chatgpt", name="ChatGPT", type="chatgpt", base_url=""))

    async def login(*, provider_id):
        """Replace only the browser boundary while persisting actual account records"""
        auth.save_chatgpt_auth(data={"access_token": provider_id, "refresh_token": provider_id, "email": f"{provider_id}@example.com"}, provider_id=provider_id)

    async def discover(*, definition):
        """Return the same model for independent account groups"""
        assert auth.load_chatgpt_auth(provider_id=definition.id)["access_token"] == definition.id
        return [{"id": "shared", "display_name": "Shared", "context_window": 1000, "input_price": 0, "output_price": 0}]

    async def spinner(*, fn, **kwargs):
        """Execute the catalog synchronization without terminal animation"""
        return fn()

    plugin.authenticate = login
    plugin.discovery = discover
    monkeypatch.setattr(target=api, name="with_spinner", value=spinner)

    for _ in range(2):
        await api._connect_oauth_provider(provider_service=bundle.providers, shell=Mock(), ui=Mock())

    views = bundle.providers.list_providers()
    assert [item.descriptor.id for item in views] == ["chatgpt", "chatgpt-2"]
    assert all(f"{item.descriptor.id}@example.com" in item.descriptor.name for item in views)

    async def select(**kwargs):
        """Select the second account's identical model in the production models handler"""
        assert [model.provider_id for model in kwargs["api_models"][:2]] == ["chatgpt", "chatgpt-2"]
        return 1

    monkeypatch.setattr(target=interactive, name="select_api_model_menu", value=select)
    plugin.schedule_usage_refresh = None
    result = await interactive._run_model_menu(result=SlashResult(), services=SimpleNamespace(settings=settings, providers=bundle.providers), shell=Mock())
    assert result.switch_api == "chatgpt-2"
    assert result.switch_api_model == "shared"
    assert state["active_api"] == "chatgpt-2"

    async def failed_login(*, provider_id):
        """Fail the next sign-in without mutating existing credentials"""
        assert provider_id == "chatgpt-3"
        raise RuntimeError("cancelled")

    async def card(**kwargs):
        """Consume the expected authentication failure dialog"""
        return None

    plugin.authenticate = failed_login
    monkeypatch.setattr(target=api, name="card_menu", value=card)
    await api._connect_oauth_provider(provider_service=bundle.providers, shell=Mock(), ui=Mock())
    assert bundle.providers.get_provider(provider_id="chatgpt-3") is None
    assert all(item.authenticated for item in bundle.providers.list_providers())
