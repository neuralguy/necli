import json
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
    shell = SimpleNamespace(ui=SimpleNamespace(localization=SimpleNamespace(t=translate)), print_block=record)
    arguments = dict(model='test', session=SimpleNamespace(), skills=repository, services=services, shell=shell)
    await _handle_slash(cmd=f'/plugin install {source}', **arguments)
    assert reconnects == [True]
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
    choices = iter([2, 0, 0])
    titles = []

    async def choose(**kwargs):
        """Select the installed plugin and its first instruction"""
        titles.append(kwargs['title'])
        return next(choices)

    def translate(*, key):
        """Expose translation keys without requiring a terminal"""
        return key

    monkeypatch.setattr(target=menu, name='card_menu', value=choose)
    context = SimpleNamespace(rest='', services=SimpleNamespace(plugins=storage), skills=FilesystemSkillRepository(), shell=SimpleNamespace(ui=SimpleNamespace(localization=SimpleNamespace(t=translate))))
    result = await plugins_interactive(context=context)
    assert result.plugin_prompt
    assert titles == ['plugin.title', 'demo', 'demo']


@pytest.mark.asyncio
async def test_plugin_prompt_reaches_queued_turn(monkeypatch):
    """Verify command dispatch forwards the expanded prompt to agent execution"""
    calls = []

    async def dispatch(**kwargs):
        """Return a plugin invocation result"""
        return SlashResult(plugin_prompt='Run package instruction')

    async def apply(**kwargs):
        """Accept the neutral slash result"""
        return False

    async def run(**kwargs):
        """Capture the actual agent turn boundary"""
        calls.append(kwargs)

    def ignore(**kwargs):
        """Accept presentation callbacks for the isolated dispatch path"""
        return None

    def add(kind, payload):
        """Accept persisted presentation output"""
        assert kind == 'raw_console'

    monkeypatch.setattr(target=command_dispatch, name='_handle_slash', value=dispatch)
    monkeypatch.setattr(target=command_dispatch, name='handle_slash_result', value=apply)
    monkeypatch.setattr(target=command_dispatch, name='_run_turn', value=run)
    monkeypatch.setattr(target=command_dispatch, name='_refresh_status', value=ignore)
    monkeypatch.setattr(target=command_dispatch, name='_queue_background_resume', value=ignore)
    state = SimpleNamespace(shell=object(), cur_model='test', session=object(), agent_run=SimpleNamespace(context=SimpleNamespace(skills=object())), frontend_services=object(), insights_tasks=None, insights_generate=None, settings_action=None, telegram_bridge=None, projection=SimpleNamespace(render_store=SimpleNamespace(add=add)))
    await command_dispatch._run_slash(state=state, text='/demo:review', console=Console(file=StringIO()))
    assert calls == [{'state': state, 'texts': ['Run package instruction'], 'tg_bridge': None}]
