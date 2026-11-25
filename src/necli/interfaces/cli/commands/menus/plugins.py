import asyncio
import shlex

from necli.interfaces.cli.commands.definitions.contracts import CommandContext, SlashResult
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.overlays import ask_text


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
        return SlashResult(plugin_prompt=f"{skill.body.replace('$ARGUMENTS', user_arguments)}\n\n{user_arguments}".strip())

    if action == 'marketplace':
        if len(arguments) == 2 and arguments[1] == 'list':
            for entry in manager.marketplaces():
                context.shell.print_block(renderable=f"{entry['name']} — {entry['source']}")

            return SlashResult()

        if len(arguments) != 3:
            raise ValueError('Usage: /plugin marketplace add|remove|browse SOURCE_OR_NAME')

        operation, value = arguments[1:]

        if operation == 'add':
            await asyncio.to_thread(manager.add_marketplace, source=value)
        elif operation == 'remove':
            await asyncio.to_thread(manager.remove_marketplace, name=value)
        elif operation == 'browse':
            entries = await asyncio.to_thread(manager.discover, name=value)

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
            await asyncio.to_thread(manager.install, source=value)
        elif action == 'update':
            await asyncio.to_thread(manager.update, name=value)
        elif action == 'remove':
            await asyncio.to_thread(manager.remove, name=value)
        elif action in {'enable', 'disable'}:
            await asyncio.to_thread(manager.set_enabled, name=value, enabled=action == 'enable')
        else:
            raise ValueError(f"Unknown plugin operation: {action}")

        if action in {'remove', 'disable', 'update'}:
            for name in list(context.skills.state.active):
                if name.startswith(f'{value}:'):
                    context.skills.deactivate(name=name)

        await asyncio.to_thread(context.services.integrations.reconnect_mcp)

    context.shell.print_block(renderable=translate(key='plugin.done'))
    return SlashResult()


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

    while True:
        installed = manager.list()
        markets = manager.marketplaces()
        items = [{'label': translate(key='plugin.install')}, {'label': translate(key='plugin.marketplace_add')}]

        for entry in installed:
            status = translate(key='plugin.disabled')

            if entry['enabled']:
                status = translate(key='plugin.enabled')

            items.append({'label': entry['name'], 'hint': f"{status} {entry['version']} {entry['description']}"})

        for entry in markets:
            items.append({'label': f"{translate(key='plugin.marketplace')}: {entry['name']}", 'hint': entry['source']})

        choice = await card_menu(current=cursor, items=items, title=translate(key='plugin.title'), ui=ui, shell=context.shell, framed=True)

        if choice is None:
            return SlashResult()

        cursor = choice

        if choice in {0, 1}:
            source = await ask_text(label=translate(key='plugin.source'), ui=ui, shell=context.shell)

            if source:
                arguments = ['install', source]

                if choice == 1:
                    arguments = ['marketplace', 'add', source]

                await _execute(context=context, arguments=arguments)

            continue

        index = choice - 2

        if index >= len(installed):
            market = markets[index - len(installed)]
            entries = await asyncio.to_thread(manager.discover, name=market['name'])
            catalog_items = [{'label': entry['name'], 'hint': entry.get('description', '')} for entry in entries]
            catalog_items.append({'label': translate(key='plugin.marketplace_remove')})
            selected = await card_menu(items=catalog_items, title=market['name'], ui=ui, shell=context.shell)

            if selected == len(entries):
                await _execute(context=context, arguments=['marketplace', 'remove', market['name']])
            elif selected is not None:
                await _execute(context=context, arguments=['install', f"{entries[selected]['name']}@{market['name']}"])

            continue

        entry = installed[index]
        toggle = 'enable'

        if entry['enabled']:
            toggle = 'disable'

        actions = ['run', toggle, 'update', 'remove']
        selected = await card_menu(items=[{'label': translate(key=f'plugin.{action}')} for action in actions], title=entry['name'], facts=[entry['description'], entry['source']], ui=ui, shell=context.shell)

        if selected is None:
            continue

        action = actions[selected]

        if action == 'run':
            skills = [skill for skill in context.skills.list() if skill.name.startswith(f"{entry['name']}:")]

            if not skills:
                context.shell.print_block(renderable=translate(key='plugin.no_instructions'))
                continue

            selected_skill = await card_menu(items=[{'label': skill.name, 'hint': skill.description} for skill in skills], title=entry['name'], ui=ui, shell=context.shell)

            if selected_skill is None:
                continue

            return await _execute(context=context, arguments=['run', skills[selected_skill].name])

        await _execute(context=context, arguments=[action, entry['name']])
