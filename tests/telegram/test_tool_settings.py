from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from necli.application.tools.service import ToolService
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.files.read import TOOL as READ_TOOL
from necli.infrastructure.tools.finish import TOOL as FINISH_TOOL
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.interfaces.telegram.tool_settings import show_tools


class ToolSettingsTests(IsolatedAsyncioTestCase):
    """Verify tool availability actions in Telegram settings"""

    async def test_only_configurable_tools_have_actions(self):
        """List only configurable tools and save a toggle through the panel"""
        settings = Mock()
        settings.get.return_value = []
        registry = ToolRegistry()
        registry.register(tool=FINISH_TOOL)
        registry.register(tool=READ_TOOL)
        catalog = RegistryToolCatalog(registry=registry, settings=settings)
        services = SimpleNamespace(tools=ToolService(catalog=catalog, settings=settings))
        panel = Mock(show=AsyncMock())

        await show_tools(panel=panel, services=services)

        buttons = panel.show.await_args.kwargs["buttons"]
        assert [action.keywords["tool"]["name"] for _, action in buttons] == ["read"]
        await buttons[0][1]()
        await panel.show.await_args.kwargs["buttons"][0][1]()
        settings.set_value.assert_called_once_with(key="disabled_tools", value=["read"])
