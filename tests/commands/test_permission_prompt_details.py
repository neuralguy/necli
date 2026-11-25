from types import SimpleNamespace
from unittest.mock import Mock

from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.interfaces.cli.commands import permission_prompt
from necli.interfaces.cli.commands.permission_prompt import PermissionOverlay


def test_permission_details_scroll_and_destructive_enter_denies(monkeypatch):
    """Keep the complete command accessible and digits nonconfirming"""
    monkeypatch.setattr(permission_prompt, 'paint', lambda *, text, **kwargs: text)
    monkeypatch.setattr(permission_prompt, 'ansi_style', lambda **kwargs: '')
    monkeypatch.setattr(permission_prompt, 'row', lambda **kwargs: kwargs['label'] + ' ' + kwargs['hint'])
    monkeypatch.setattr(permission_prompt, '_preview', lambda **kwargs: str(kwargs['request'].parameters))
    monkeypatch.setattr(permission_prompt, 'current_ui_settings', lambda: SimpleNamespace(get=lambda *, key: {'menu_icons.enabled': '+', 'menu_icons.disabled': '-'}[key]))
    command = 'BEGIN-' + 'x' * 900 + '-END'
    overlay = PermissionOverlay(request=PermissionRequest(operation='shell', resources=('/target',), risk=RiskAssessment(level='destructive', facts=('irreversible',)), parameters={'command': command, 'cwd': '/workspace'}), emoji='!', label='Shell', color_role='error')
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 14)
    overlay.finish = Mock()
    overlay.handle_key(key='enter', event=None)
    overlay.finish.assert_called_once_with(4)
    overlay.finish.reset_mock()
    overlay.handle_key(key='1', event=None)
    assert overlay.selected == 0
    overlay.finish.assert_not_called()
    frames = []

    for _ in range(120):
        frames.append(overlay.render(width=32))
        overlay.handle_key(key='pagedown', event=None)

    rendered = '\n'.join(frames)
    assert 'BEGIN-' in rendered
    assert '-END' in rendered
    assert '/workspace' in rendered
    assert 'destructive' in rendered
    assert '1' in overlay.hint() and 'Enter' in overlay.hint()


