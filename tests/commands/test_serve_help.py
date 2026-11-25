from unittest.mock import Mock

from necli.interfaces.cli.commands.menus.help import _help_sections
from necli.interfaces.shared.localization import Localization


def test_help_describes_server_protocol_in_both_languages(bound_ui_settings):
    """Expose the HTTP endpoints and authentication settings in localized help"""
    for language in ("en", "ru"):
        sections = _help_sections(localization=Localization(settings=Mock(get=Mock(return_value=language))))
        bodies = [item.body for section in sections for page in section.pages for item in page.items]
        server_help = next(body for body in bodies if "GET /health" in body)
        assert "POST /run" in server_help
        assert "NECLI_SERVE_TOKEN" in server_help
        assert "--allow-all" in server_help
