import json
from unittest.mock import Mock

from prompt_toolkit.buffer import Buffer

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import RESET, cell_width, strip_ansi, role_bg
from necli.interfaces.cli.ui.configuration.themes import ansi_style
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.shared.localization import Localization
from tests.commands.test_stage10_5_params_menu_di import Settings
import subprocess
from io import StringIO

from rich.console import Console
from pathlib import Path
from types import SimpleNamespace

import pytest

from necli.infrastructure.configuration import mcp, paths
from necli.infrastructure import plugins
from necli.infrastructure.hooks import config as hook_config
from necli.infrastructure.plugins import FilesystemPluginManager
from necli.infrastructure.skills.filesystem import FilesystemSkillRepository
from necli.interfaces.cli.commands.menus import plugins as menu
from necli.interfaces.cli.commands.menus.plugins import plugins_interactive
from necli.interfaces.cli.commands.slash import _handle_slash
from necli.interfaces.cli.commands import command_dispatch
from necli.interfaces.cli.commands.definitions.contracts import SlashResult


def package(*, directory: Path, name: str = 'demo') -> Path:
    """Create a representative local package with all supported components"""
    (directory / '.claude-plugin').mkdir(parents=True)
    (directory / '.claude-plugin/plugin.json').write_text(data=json.dumps(obj={'name': name, 'version': '1.0', 'description': 'Example'}), encoding='utf-8')
    (directory / 'skills/review').mkdir(parents=True)
    (directory / 'skills/review/SKILL.md').write_text(data='---\nname: review\ndescription: Review code\n---\nReview $ARGUMENTS from ${CLAUDE_PLUGIN_ROOT}', encoding='utf-8')
    (directory / 'commands').mkdir()
    (directory / 'commands/check.md').write_text(data='Check $ARGUMENTS', encoding='utf-8')
    (directory / '.mcp.json').write_text(data=json.dumps(obj={'mcpServers': {'example': {'command': 'python', 'args': ['${CLAUDE_PLUGIN_ROOT}/server.py']}}}), encoding='utf-8')
    (directory / 'hooks').mkdir()
    (directory / 'hooks/hooks.json').write_text(data=json.dumps(obj={'hooks': {'PreToolUse': [{'matcher': '*', 'hooks': [{'type': 'command', 'command': 'true'}]}]}}), encoding='utf-8')
    return directory


@pytest.fixture
def storage(tmp_path, monkeypatch):
    """Isolate actual runtime discovery and configuration from user data"""
    directory = tmp_path / 'data'
    monkeypatch.setattr(target=plugins, name='BASE_DIR', value=directory)
    monkeypatch.setattr(target=paths, name='USER_SKILLS_DIR', value=directory / 'skills')
    monkeypatch.setattr(target=mcp, name='MCP_FILE', value=directory / 'mcp.json')
    monkeypatch.setattr(target=hook_config, name='HOOKS_FILE', value=directory / 'hooks.json')
    monkeypatch.setattr(target=hook_config, name='_cache', value=None)
    return FilesystemPluginManager()


def test_install_runtime_discovery_disable_update_remove(tmp_path, storage):
    """Exercise persistence and actual skill, MCP, and hook discovery paths"""
    source = package(directory=tmp_path / 'package')
    entry = storage.install(source=str(source))
    root = storage.directory / entry['directory']
    repository = FilesystemSkillRepository()
    assert {skill.name for skill in repository.list()} >= {'demo:review', 'demo:check'}
    assert str(root) in repository.read(name='demo:review')
    assert mcp.get_server(server_id='plugin_demo_example')['args'] == [f'{root}/server.py']
    assert hook_config.load_hooks()['PreToolUse'][0].hooks[0].command == 'true'
    storage.set_enabled(name='demo', enabled=False)
    assert repository.load(name='demo:review') is None
    assert mcp.list_servers() == []
    assert hook_config.load_hooks() == {}
    storage.update(name='demo')
    assert storage.list()[0]['enabled'] is False
    storage.set_enabled(name='demo', enabled=True)
    assert repository.load(name='demo:review') is not None
    storage.remove(name='demo')
    assert storage.list() == []
    assert source.exists()
    assert not root.exists()
    assert repository.load(name='demo:review') is None


def test_marketplace_install_and_missing_entry(tmp_path, storage):
    """Exercise local marketplace browsing and isolated package acquisition"""
    market = tmp_path / 'market'
    package(directory=market / 'packages/demo')
    (market / '.claude-plugin').mkdir()
    (market / '.claude-plugin/marketplace.json').write_text(data=json.dumps(obj={'name': 'examples', 'plugins': [{'name': 'demo', 'source': './packages/demo'}]}), encoding='utf-8')
    storage.add_marketplace(source=str(market))
    assert storage.discover(name='examples')[0]['name'] == 'demo'
    assert storage.install(source='demo@examples')['name'] == 'demo'

    with pytest.raises(expected_exception=ValueError, match='Plugin not found'):
        storage.install(source='missing@examples')

    storage.remove_marketplace(name='examples')
    assert storage.marketplaces() == []
    assert storage.list()[0]['name'] == 'demo'


@pytest.mark.parametrize(argnames='component,value,message', argvalues=[('.mcp.json', {'mcpServers': {'remote': {'type': 'http', 'url': 'https://example.com'}}}, 'unsupported transport'), ('hooks/hooks.json', {'hooks': {'SessionStart': []}}, 'Unsupported plugin hook events'), ('.claude-plugin/plugin.json', {'name': '../escape'}, 'Invalid plugin identifier'), ('.claude-plugin/plugin.json', {'name': 'demo', 'skills': ['../../outside']}, 'escapes plugin directory')])
def test_failed_install_preserves_previous_snapshot(tmp_path, storage, component, value, message):
    """Reject unsupported packages without changing an existing installation"""
    source = package(directory=tmp_path / 'source')
    previous = storage.install(source=str(source))
    (source / component).write_text(data=json.dumps(obj=value), encoding='utf-8')

    with pytest.raises(expected_exception=ValueError, match=message):
        storage.update(name='demo')

    assert storage.list() == [previous]
    assert (storage.directory / previous['directory']).exists()


def test_git_install_and_update(tmp_path, storage):
    """Clone and update a real Git repository without network access"""
    source = package(directory=tmp_path / 'repo')

    for args in (['init', str(source)], ['-C', str(source), 'add', '.'], ['-C', str(source), '-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '-m', 'Initial package']):
        subprocess.run(args=['git', *args], check=True, capture_output=True)

    storage.install(source=source.as_uri())
    (source / 'commands/check.md').write_text(data='Updated instruction', encoding='utf-8')
    subprocess.run(args=['git', '-C', str(source), 'add', '.'], check=True, capture_output=True)
    subprocess.run(args=['git', '-C', str(source), '-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '-m', 'Update instruction'], check=True, capture_output=True)
    storage.update(name='demo')
    assert next(skill for skill in storage.skills() if skill.name == 'demo:check').body == 'Updated instruction'


@pytest.mark.asyncio
async def test_slash_install_and_run(tmp_path, storage):
    """Exercise real slash dispatch, manager persistence, and instruction expansion"""
    source = package(directory=tmp_path / 'package')
    output = []
    reconnects = []

    def reconnect():
        """Record the integration refresh requested by command dispatch"""
        reconnects.append(True)

    def translate(*, key):
        """Return a visible translation key for the command output"""
        return key

    def record(*, renderable):
        """Collect presented command output"""
        output.append(renderable)

    def diagnostic(**kwargs):
        """Accept diagnostics through the injected sink contract"""
        assert kwargs

    repository = FilesystemSkillRepository()
    services = SimpleNamespace(plugins=storage, integrations=SimpleNamespace(reconnect_mcp=reconnect), diagnostics=SimpleNamespace(record=diagnostic), tools=object())
    shell = SimpleNamespace(ui=SimpleNamespace(localization=SimpleNamespace(t=translate)), print_block=record, set_dynamic=Mock(), clear_dynamic=Mock())
    arguments = dict(model='test', session=SimpleNamespace(), skills=repository, services=services, shell=shell)
    await _handle_slash(cmd=f'/plugin install {source}', **arguments)
    assert reconnects == [True]
    assert output == []
    result = await _handle_slash(cmd='/demo:review changed files', **arguments)
    assert 'Review changed files from' in result.plugin_prompt
    assert '$ARGUMENTS' not in result.plugin_prompt
    context = SimpleNamespace(rest='run demo:check "two files"', services=services, skills=repository, shell=shell)
    result = await plugins_interactive(context=context)
    assert 'two files' in result.plugin_prompt
    storage.set_enabled(name='demo', enabled=False)

    with pytest.raises(expected_exception=ValueError, match='not found'):
        await plugins_interactive(context=context)


@pytest.mark.asyncio
async def test_interactive_menu_runs_installed_instruction(tmp_path, storage, monkeypatch):
    """Exercise installed package selection and the instruction picker"""
    storage.install(source=str(package(directory=tmp_path / 'package')))
    choices = iter([0, 0])
    titles = []

    async def choose(**kwargs):
        """Select the installed plugin and its first instruction"""
        titles.append(kwargs['title'])
        return next(choices)

    def translate(*, key):
        """Expose translation keys without requiring a terminal"""
        return key

    async def run_overlay(overlay):
        """Select the first installed plugin from the initial tab"""
        assert overlay.tab == 0
        assert overlay.items[0]['label'] == 'demo'
        return 0

    monkeypatch.setattr(target=menu, name='card_menu', value=choose)
    context = SimpleNamespace(rest='', services=SimpleNamespace(plugins=storage), skills=FilesystemSkillRepository(), shell=SimpleNamespace(ui=SimpleNamespace(localization=SimpleNamespace(t=translate), settings=SimpleNamespace(get=lambda *, key: {'colors': {'bg_select': '#222222'}, 'styles.strong': 'bold', 'styles.secondary': 'dim'}[key])), run_overlay=run_overlay))
    result = await plugins_interactive(context=context)
    assert result.plugin_prompt
    assert titles == ['demo', 'demo']


@pytest.mark.parametrize(argnames='entry,market,expected', argvalues=[
    ({'source': {'source': 'github', 'repo': 'owner/plugin'}}, 'owner/market', 'https://github.com/owner/plugin'),
    ({'source': {'source': 'url', 'url': 'https://github.com/owner/plugin.git'}}, 'owner/market', 'https://github.com/owner/plugin'),
    ({'source': './plugins/demo'}, 'owner/market', 'https://github.com/owner/market'),
    ({'source': './plugins/demo', 'repository': 'git@github.com:owner/plugin.git'}, 'owner/market', 'https://github.com/owner/plugin'),
    ({'source': './plugins/demo', 'homepage': 'https://example.com/plugin'}, 'owner/market', 'https://example.com/plugin'),
])
def test_marketplace_repository_link(entry, market, expected):
    """Resolve repository metadata and supported marketplace source formats"""
    assert menu._repository_url(entry=entry, marketplace_source=market) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(argnames='install', argvalues=[True, False])
async def test_marketplace_detail_and_explicit_install(tmp_path, storage, monkeypatch, install):
    """Browse real catalog data and install only after confirming the detail card"""
    market = tmp_path / 'market'
    package(directory=market / 'packages/demo')
    (market / '.claude-plugin').mkdir()
    description = 'Full plugin description with all capabilities and usage details ' * 12
    catalog = {'name': 'examples', 'plugins': [{'name': 'demo', 'source': './packages/demo', 'description': description, 'repository': 'https://github.com/owner/demo', 'version': '1.0'}]}
    (market / '.claude-plugin/marketplace.json').write_text(data=json.dumps(obj=catalog), encoding='utf-8')
    storage.add_marketplace(source=str(market))

    if install:
        choices = iter([0, 0, None])
    else:
        choices = iter([0, None, None])

    calls = []
    frames = []
    active = {}

    def translate(*, key):
        """Expose translation keys for operation and detail assertions"""
        return key

    def setting(*, key):
        """Provide spinner animation and text style settings"""
        return {'spinner.frames': ['a', 'b'], 'colors': {'info': '#ffffff', 'bg_select': '#222222'}, 'styles.strong': 'bold', 'styles.secondary': 'dim'}[key]

    def dynamic(*, key, renderable):
        """Render the actual dynamic progress callback at registration"""
        active[key] = renderable
        frames.append(renderable().plain)

    def clear(*, key):
        """Remove completed dynamic operation output"""
        del active[key]

    async def choose(**kwargs):
        """Inspect each navigation boundary before selecting an action"""
        calls.append(kwargs)
        assert not active

        if kwargs['title'] == 'demo':
            assert storage.list() == []
            assert kwargs['facts'][0] == description
            assert 'https://github.com/owner/demo' in kwargs['facts'][1]
            assert kwargs['facts_style'] == 'secondary'
            assert kwargs['wrap_facts'] is True
            assert kwargs['framed'] is True
            assert kwargs['items'] == [{'label': 'plugin.install'}]

        return next(choices)

    roots = []

    async def run_overlay(overlay):
        """Open the marketplace tab and return after browsing its catalog"""
        roots.append(overlay)
        overlay.tab = 1

        if len(roots) == 1:
            return 0

        return None

    shell = SimpleNamespace(ui=SimpleNamespace(localization=SimpleNamespace(t=translate), settings=SimpleNamespace(get=setting)), set_dynamic=dynamic, clear_dynamic=clear, print_block=Mock(), run_overlay=run_overlay)
    reconnect = Mock()
    context = SimpleNamespace(rest='', services=SimpleNamespace(plugins=storage, integrations=SimpleNamespace(reconnect_mcp=reconnect)), skills=FilesystemSkillRepository(), shell=shell)
    monkeypatch.setattr(target=menu, name='card_menu', value=choose)
    await plugins_interactive(context=context)
    assert [call['title'] for call in calls] == ['examples', 'demo', 'examples']
    assert calls[2]['current'] == 0
    assert roots[1].tab == 1
    assert bool(storage.list()) == install
    assert not active
    assert any('plugin.loading_marketplace' in frame for frame in frames)

    if install:
        assert any('plugin.installing' in frame for frame in frames)
        assert any('mcp.reconnecting' in frame for frame in frames)
        reconnect.assert_called_once_with()
        assert FilesystemSkillRepository().load(name='demo:review') is not None
    else:
        reconnect.assert_not_called()
        assert not any('plugin.installing' in frame for frame in frames)


@pytest.mark.parametrize(argnames='empty', argvalues=[True, False])
def test_plugin_catalog_tabs_search_and_add_action(tmp_path, empty):
    """Exercise real tab keys, source search, blank separation and add selection"""
    settings = UiSettingsAdapter(general=Settings(), file=tmp_path / 'ui.toml')
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)
    installed = []
    markets = []

    if not empty:
        installed = [{'name': 'demo', 'source': 'demo@examples', 'enabled': True, 'description': 'Review code', 'version': '1.0'}]
        markets = [{'name': 'examples', 'source': 'owner/market'}]

    shell = SimpleNamespace(overlay_buffer=Buffer(), overlay_budget=lambda: 30)
    overlay = menu.PluginCatalog(installed=installed, markets=markets, tab=0, current=0, shell=shell, ui=ui)
    overlay.shell = shell
    assert overlay.catalog
    assert overlay.items[-2] == {'separator': True}
    assert overlay.items[-1]['label'] == ui.localization.t(key='plugin.install')
    with use_ui_settings(settings=settings):
        rendered = overlay.render(width=100)

    assert ui.localization.t(key='plugin.marketplaces') in rendered

    if not empty:
        assert overlay.items[0]['cols'] == ['examples']
        overlay.text = 'examples'
        overlay.on_text_changed(text='examples')
        assert overlay.items[0]['label'] == 'demo'
        with use_ui_settings(settings=settings):
            assert 'examples' in overlay.render(width=100)

    selected_style = role_bg(role='bg_select', settings=settings) + ansi_style(name='strong', settings=settings)
    assert f'{selected_style} {overlay.labels[0]} {RESET}' in overlay.card_title
    old_version = overlay.version()
    assert overlay.handle_key(key='right', event=None)
    assert overlay.tab == 1
    assert f'{selected_style} {overlay.labels[1]} {RESET}' in overlay.card_title
    assert overlay.version() != old_version
    assert overlay.items[-1]['label'] == ui.localization.t(key='plugin.marketplace_add')
    overlay.text = 'no matches'
    overlay.on_text_changed(text='no matches')
    assert len(overlay.items) == 2
    assert overlay.selected == 1
    assert overlay.items[0] == {'separator': True}
    assert overlay.handle_key(key='left', event=None)
    assert overlay.tab == 0

    if not empty:
        assert overlay.text == 'examples'
        assert overlay.items[0]['label'] == 'demo'

    assert overlay.handle_key(key='right', event=None)
    assert overlay.text == 'no matches'
    assert overlay.selected == 1


@pytest.mark.parametrize(argnames='terminal_width', argvalues=[40, 120, 240])
@pytest.mark.parametrize(argnames='long_tab', argvalues=[0, 1])
def test_plugin_catalog_width_is_shared(tmp_path, terminal_width, long_tab):
    """Keep both rendered tab frames equally wide before and after filtering"""
    settings = UiSettingsAdapter(general=Settings(), file=tmp_path / 'ui.toml')
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)
    installed = [{'name': 'demo', 'source': 'demo@examples', 'enabled': True, 'description': 'Review code', 'version': '1.0'}]
    markets = [{'name': 'examples', 'source': 'owner/market'}]

    if long_tab == 0:
        installed[0]['source'] = f"demo@{'marketplace' * 12}"
    else:
        markets[0]['source'] = f"https://github.com/owner/{'repository' * 12}"

    shell = SimpleNamespace(overlay_buffer=Buffer(), overlay_budget=lambda: 30)
    overlay = menu.PluginCatalog(installed=installed, markets=markets, tab=0, current=0, shell=shell, ui=ui)
    overlay.shell = shell
    widths = []

    with use_ui_settings(settings=settings):
        for key in ['right', 'left', 'right']:
            rendered = strip_ansi(s=overlay.render(width=terminal_width))
            widths.append(cell_width(s=rendered.splitlines()[0]))
            overlay.handle_key(key=key, event=None)

        overlay.text = 'no matches'
        overlay.on_text_changed(text=overlay.text)
        rendered = strip_ansi(s=overlay.render(width=terminal_width))
        widths.append(cell_width(s=rendered.splitlines()[0]))

    assert len(set(widths)) == 1
    assert widths[0] <= terminal_width
    assert widths[0] > min(terminal_width, 60) - 1


@pytest.mark.asyncio
async def test_failed_install_clears_progress(tmp_path, storage):
    """Propagate acquisition errors and remove progress without reconnecting"""
    shell = SimpleNamespace(ui=SimpleNamespace(localization=SimpleNamespace(t=lambda *, key: key)), set_dynamic=Mock(), clear_dynamic=Mock(), print_block=Mock())
    reconnect = Mock()
    context = SimpleNamespace(rest=f'install {tmp_path / "missing"}', services=SimpleNamespace(plugins=storage, integrations=SimpleNamespace(reconnect_mcp=reconnect)), shell=shell)

    with pytest.raises(expected_exception=ValueError, match='Expected an existing directory'):
        await plugins_interactive(context=context)

    shell.set_dynamic.assert_called_once()
    shell.clear_dynamic.assert_called_once_with(key='menu-wait')
    reconnect.assert_not_called()
    assert storage.list() == []


@pytest.mark.asyncio
async def test_plugin_prompt_reaches_queued_turn(monkeypatch):
    """Verify command dispatch forwards the expanded prompt to the agent queue"""
    calls = []

    async def dispatch(**kwargs):
        """Return a plugin invocation result"""
        return SlashResult(plugin_prompt='Run package instruction')

    async def apply(**kwargs):
        """Accept the neutral slash result"""
        return False

    def submit_user(*, text):
        """Capture the queued instruction"""
        calls.append(text)

    def ignore(**kwargs):
        """Accept presentation callbacks for the isolated dispatch path"""
        return None

    def add(kind, payload):
        """Accept persisted presentation output"""
        assert kind == 'raw_console'

    monkeypatch.setattr(target=command_dispatch, name='_handle_slash', value=dispatch)
    monkeypatch.setattr(target=command_dispatch, name='handle_slash_result', value=apply)
    monkeypatch.setattr(target=command_dispatch, name='_refresh_status', value=ignore)
    monkeypatch.setattr(target=command_dispatch, name='_queue_background_resume', value=ignore)
    state = SimpleNamespace(shell=object(), cur_model='test', session=object(), agent_run=SimpleNamespace(context=SimpleNamespace(skills=object())), agent_queue=SimpleNamespace(submit_user=submit_user), frontend_services=object(), insights_tasks=None, insights_generate=None, settings_action=None, telegram_bridge=None, projection=SimpleNamespace(render_store=SimpleNamespace(add=add)))
    await command_dispatch._run_slash(state=state, text='/demo:review', console=Console(file=StringIO()))
    assert calls == ['Run package instruction']
