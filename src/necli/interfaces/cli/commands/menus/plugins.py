import shlex
from functools import partial

from necli.application.skills.service import format_skill_instructions
from necli.interfaces.cli.commands.definitions.contracts import CommandContext, SlashResult
from necli.interfaces.cli.commands.menus._style import CardMenu, card_menu, with_spinner
from necli.interfaces.cli.ui.configuration.themes import ansi_style
from necli.interfaces.cli.ui.overlays import RESET, ask_text, role_bg


async def _execute(*, context: CommandContext, arguments: list[str]) -> SlashResult:
    """Execute one plugin management operation or instruction"""
    manager = context.services.plugins
    translate = context.shell.ui.localization.t

    if manager is None:
        raise RuntimeError('Plugin manager is not configured')

    action = arguments[0]

    if action == 'list':
        for entry in manager.list():
            status = translate(key='plugin.disabled')

            if entry['enabled']:
                status = translate(key='plugin.enabled')

            context.shell.print_block(renderable=f"{entry['name']} {entry['version']} [{status}] {entry['description']}")

        return SlashResult()

    if action == 'run' and len(arguments) >= 2:
        skill = context.skills.load(name=arguments[1])

        if skill is None or ':' not in skill.name:
            raise ValueError(f"Plugin instruction not found: {arguments[1]}")

        user_arguments = shlex.join(split_command=arguments[2:])
        return SlashResult(skill_prompt=format_skill_instructions(skill=skill, arguments=user_arguments))

    if action == 'marketplace':
        if len(arguments) == 2 and arguments[1] == 'list':
            for entry in manager.marketplaces():
                context.shell.print_block(renderable=f"{entry['name']} — {entry['source']}")

            return SlashResult()

        if len(arguments) != 3:
            raise ValueError('Usage: /plugin marketplace add|remove|browse SOURCE_OR_NAME')

        operation, value = arguments[1:]

        if operation == 'add':
            await with_spinner(label=translate(key='plugin.adding_marketplace'), fn=partial(manager.add_marketplace, source=value), shell=context.shell, ui=context.shell.ui)
        elif operation == 'remove':
            await with_spinner(label=translate(key='plugin.marketplace_remove'), fn=partial(manager.remove_marketplace, name=value), shell=context.shell, ui=context.shell.ui)
        elif operation == 'browse':
            entries = await with_spinner(label=translate(key='plugin.loading_marketplace'), fn=partial(manager.discover, name=value), shell=context.shell, ui=context.shell.ui)

            for entry in entries:
                context.shell.print_block(renderable=f"{entry['name']}@{value} — {entry.get('description', '')}")

            return SlashResult()
        else:
            raise ValueError(f"Unknown marketplace operation: {operation}")
    else:
        if len(arguments) != 2:
            raise ValueError('Usage: /plugin install SOURCE | enable|disable|update|remove NAME | run PLUGIN:SKILL [ARGS]')

        value = arguments[1]

        if action == 'install':
            await with_spinner(label=translate(key='plugin.installing'), fn=partial(manager.install, source=value), shell=context.shell, ui=context.shell.ui)
        elif action == 'update':
            await with_spinner(label=translate(key='plugin.updating'), fn=partial(manager.update, name=value), shell=context.shell, ui=context.shell.ui)
        elif action == 'remove':
            await with_spinner(label=translate(key='plugin.remove'), fn=partial(manager.remove, name=value), shell=context.shell, ui=context.shell.ui)
        elif action in {'enable', 'disable'}:
            await with_spinner(label=translate(key=f'plugin.{action}'), fn=partial(manager.set_enabled, name=value, enabled=action == 'enable'), shell=context.shell, ui=context.shell.ui)
        else:
            raise ValueError(f"Unknown plugin operation: {action}")

        if action in {'remove', 'disable', 'update'}:
            for name in list(context.skills.state.active):
                if name.startswith(f'{value}:'):
                    context.skills.deactivate(name=name)

        await with_spinner(label=translate(key='mcp.reconnecting'), fn=context.services.integrations.reconnect_mcp, shell=context.shell, ui=context.shell.ui)

    return SlashResult()


def _repository_url(*, entry: dict, marketplace_source: str) -> str:
    """Resolve the repository link from catalog metadata or its marketplace source"""
    source = entry.get('repository') or entry.get('homepage')

    if not source:
        location = entry['source']

        if isinstance(location, dict):
            source = location.get('repo') or location.get('url')
        else:
            source = marketplace_source

    if source.startswith('git@github.com:'):
        source = f"https://github.com/{source.removeprefix('git@github.com:')}"
    elif '://' not in source and not source.startswith(('/', '.', '~')) and source.count('/') == 1:
        source = f'https://github.com/{source}'

    return source.removesuffix('.git')


class PluginCatalog(CardMenu):
    """Present searchable plugin and marketplace tabs with separate add actions"""

    def __init__(self, *, installed: list[dict], markets: list[dict], tab: int, current: int, shell, ui) -> None:
        """Build both catalogs and restore the active tab selection"""
        self.tab = tab
        self.toggle_requested = False
        self.positions = [0, 0]
        self.queries = ['', '']
        self.labels = [ui.localization.t(key='plugin.title'), ui.localization.t(key='plugin.marketplaces')]
        self.catalogs = [[], []]

        for entry in installed:
            status = ui.localization.t(key='plugin.disabled')

            if entry['enabled']:
                status = ui.localization.t(key='plugin.enabled')

            marketplace = ui.localization.t(key='plugin.direct_source')

            if '@' in entry['source'] and not entry['source'].startswith('git@'):
                marketplace = entry['source'].rsplit('@', maxsplit=1)[1]

            self.catalogs[0].append({'label': entry['name'], 'hint': entry['description'], 'cols': [marketplace], 'badge': status, 'search': f"{entry['version']} {entry['source']}"})

        for entry in markets:
            self.catalogs[1].append({'label': entry['name'], 'hint': entry['source']})

        self.actions = [ui.localization.t(key='plugin.install'), ui.localization.t(key='plugin.marketplace_add')]
        super().__init__(items=self._tab_items(), current=current, title=self._title(ui=ui), catalog=True, shell=shell, ui=ui)

    def _title(self, *, ui) -> str:
        """Highlight the active catalog tab using the theme selection background"""
        labels = []

        for index, label in enumerate(self.labels):
            if index == self.tab:
                labels.append(f"{role_bg(role='bg_select', settings=ui.settings)}{ansi_style(name='strong', settings=ui.settings)} {label} {RESET}")
            else:
                labels.append(f"{ansi_style(name='secondary', settings=ui.settings)} {label} {RESET}")

        return f'← {labels[0]}  {labels[1]} →'

    def _tab_items(self) -> list[dict]:
        """Append a separated add action to the active catalog"""
        return [*self.catalogs[self.tab], {'separator': True}, {'label': self.actions[self.tab], 'action': True}]

    def _catalog_sizing_items(self) -> list[dict]:
        """Size both tabs against their combined catalog entries and add actions"""
        return [*self.catalogs[0], *self.catalogs[1], *({'label': label} for label in self.actions)]

    def on_text_changed(self, text: str) -> None:
        """Filter catalog entries while keeping the add action available"""
        super().on_text_changed(text=text)
        count = len(self.catalogs[self.tab])
        indices = [index for index in self._visible_indices if index < count]
        self._visible_indices = [*indices, count, count + 1]
        self.items = [self._all_items[index] for index in self._visible_indices]
        self.selected = 0

        if not indices:
            self.selected = 1

        self._refresh_selectable_prefix()

    def version(self) -> tuple:
        """Invalidate rendered catalog content when the selected tab changes"""
        return (*super().version(), self.tab)

    def hint(self) -> str:
        """Include the direct plugin toggle shortcut on the installed tab"""
        if self.tab == 0:
            return f"{super().hint()}{self.ui.settings.get(key='symbols.separator')}{self.ui.localization.t(key='plugin.toggle_hint')}"

        return super().hint()

    def handle_key(self, key: str, event) -> bool:
        """Toggle installed plugins with Space or switch searchable tabs with arrows"""
        if key in {'space', ' '} and self.tab == 0:
            choice = self._original_index()

            if choice < len(self.catalogs[0]) and not self._is_skipped(idx=self.selected):
                self.toggle_requested = True
                self.finish(result=choice)

            return True

        if key in {'left', 'right'}:
            self.positions[self.tab] = self.selected
            self.queries[self.tab] = self.text
            self.tab = 1 - self.tab
            self.card_title = self._title(ui=self.ui)
            self._all_items = self._tab_items()
            self._search_values = [self._haystack(item=item) for item in self._all_items]
            self._widths.clear()
            self.text = self.queries[self.tab]
            self.on_text_changed(text=self.text)
            self.selected = min(self.positions[self.tab], len(self.items) - 1)

            if self._is_skipped(idx=self.selected):
                self.selected = len(self.items) - 1

            self.shell.overlay_buffer.cursor_position = len(self.text)
            return True

        return super().handle_key(key=key, event=event)


async def plugins_interactive(*, context: CommandContext) -> SlashResult:
    """Open installed packages, marketplace discovery, and installation actions"""
    if context.rest.strip():
        return await _execute(context=context, arguments=shlex.split(s=context.rest))

    manager = context.services.plugins

    if manager is None:
        raise RuntimeError('Plugin manager is not configured')

    ui = context.shell.ui
    translate = ui.localization.t
    cursor = 0
    tab = 0

    while True:
        installed = manager.list()
        markets = manager.marketplaces()
        catalog = PluginCatalog(installed=installed, markets=markets, tab=tab, current=cursor, shell=context.shell, ui=ui)
        choice = await context.shell.run_overlay(catalog)
        tab = catalog.tab

        if choice is None:
            return SlashResult()

        cursor = choice

        entries_count = len(installed)

        if tab == 1:
            entries_count = len(markets)

        if choice == entries_count + 1:
            source = await ask_text(label=translate(key='plugin.source'), ui=ui, shell=context.shell)

            if source:
                arguments = ['install', source]

                if tab == 1:
                    arguments = ['marketplace', 'add', source]

                await _execute(context=context, arguments=arguments)

            continue

        if tab == 1:
            market = markets[choice]
            entries = await with_spinner(label=translate(key='plugin.loading_marketplace'), fn=partial(manager.discover, name=market['name']), shell=context.shell, ui=ui)
            catalog_items = [{'label': entry['name'], 'hint': entry.get('description', '')} for entry in entries]
            catalog_items.append({'label': translate(key='plugin.marketplace_remove')})
            catalog_cursor = 0

            while True:
                selected = await card_menu(current=catalog_cursor, items=catalog_items, title=market['name'], ui=ui, shell=context.shell, catalog=True)

                if selected is None:
                    break

                catalog_cursor = selected

                if selected == len(entries):
                    await _execute(context=context, arguments=['marketplace', 'remove', market['name']])
                    break

                plugin = entries[selected]
                repository = _repository_url(entry=plugin, marketplace_source=market['source'])
                facts = [plugin.get('description', ''), f"{translate(key='plugin.repository')}: {repository}"]

                if plugin.get('version'):
                    facts.append(f"{translate(key='plugin.version')}: {plugin['version']}")

                install = await card_menu(items=[{'label': translate(key='plugin.install')}], title=plugin['name'], facts=facts, facts_style='secondary', wrap_facts=True, framed=True, ui=ui, shell=context.shell)

                if install == 0:
                    await _execute(context=context, arguments=['install', f"{plugin['name']}@{market['name']}"])

            continue

        entry = installed[choice]
        toggle = 'enable'

        if entry['enabled']:
            toggle = 'disable'

        if catalog.toggle_requested:
            await _execute(context=context, arguments=[toggle, entry['name']])
            continue

        actions = ['run', toggle, 'update', 'remove']
        selected = await card_menu(items=[{'label': translate(key=f'plugin.{action}')} for action in actions], title=entry['name'], facts=[entry['description'], entry['source']], wrap_facts=True, ui=ui, shell=context.shell)

        if selected is None:
            continue

        action = actions[selected]

        if action == 'run':
            skills = [skill for skill in context.skills.list() if skill.name.startswith(f"{entry['name']}:")]

            if not skills:
                continue

            selected_skill = await card_menu(items=[{'label': skill.name, 'hint': skill.description} for skill in skills], title=entry['name'], ui=ui, shell=context.shell)

            if selected_skill is None:
                continue

            return await _execute(context=context, arguments=['run', skills[selected_skill].name])

        await _execute(context=context, arguments=[action, entry['name']])
