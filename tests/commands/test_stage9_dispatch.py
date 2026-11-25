import asyncio
from types import SimpleNamespace

import necli.interfaces.cli.commands.slash as slash
from necli.interfaces.cli.commands.definitions.contracts import CommandDefinition, SlashResult


def test_dispatch_accepts_new_definition_without_dispatcher_changes(monkeypatch):
    """Invoke a newly registered definition without changing the dispatcher"""
    captured = []

    async def execute(*, context):
        """Capture invocation arguments from the extension definition"""
        captured.append((context.command_name, context.rest))
        return SlashResult(poke_question=context.rest)

    definition = CommandDefinition(
        name="/extension", category="misc", desc_key="help.help", handler=execute
    )
    monkeypatch.setattr(
        target=slash, name="COMMAND_DEFINITIONS", value=(*slash.COMMAND_DEFINITIONS, definition)
    )
    result = asyncio.run(
        main=slash._handle_slash(
            cmd="/extension\targument",
            model="model",
            session=SimpleNamespace(),
            skills=object(),
            services=SimpleNamespace(
                tools=object(),
                integrations=SimpleNamespace(),
                diagnostics=SimpleNamespace(record=lambda **kwargs: None),
            ),
            shell=None,
        )
    )
    assert result.poke_question == "argument"
    assert captured == [("/extension", "argument")]


def test_unknown_empty_and_whitespace_commands():
    """Preserve whitespace parsing and unknown-command handling"""

    async def scenario():
        """Execute main and boundary command inputs"""
        for text in ("", "  ", "/unknown"):
            assert (
                await slash._handle_slash(
                    cmd=text,
                    model="model",
                    session=SimpleNamespace(),
                    skills=object(),
                    services=SimpleNamespace(
                        tools=object(),
                        integrations=SimpleNamespace(),
                        diagnostics=SimpleNamespace(record=lambda **kwargs: None),
                    ),
                    shell=None,
                )
                == SlashResult()
            )

        assert (
            await slash._handle_slash(
                cmd="/new",
                model="model",
                session=SimpleNamespace(),
                skills=object(),
                services=SimpleNamespace(
                    tools=object(),
                    integrations=SimpleNamespace(),
                    diagnostics=SimpleNamespace(record=lambda **kwargs: None),
                ),
                shell=None,
            )
        ).do_new

    asyncio.run(main=scenario())


