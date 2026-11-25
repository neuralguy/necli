import ast
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

SCOUT_BASELINE = {
    "modules": 460,
    "forbidden_edges": 321,
    "get_provider_service": 115,
    "get_tool_registry": 22,
    "get_api_session": 10,
    "use_tool_registry": 6,
    "anywhere": 5,
    "default_references": 6,
    "evidence_kind": "historical static scout, not runtime reachability",
}

OWNERS = {}

for owner, names in {
    "CORE": """
necli.core.ports.plugins
necli necli.core necli.core.json_parser necli.core.model_mapper necli.core.models necli.core.models.agent necli.core.models.background necli.core.models.constants necli.core.models.desktop necli.core.models.effects necli.core.models.events necli.core.models.filesystem necli.core.models.git necli.core.models.interaction necli.core.models.memory necli.core.models.messages necli.core.models.mode necli.core.models.permission necli.core.models.planning necli.core.models.primitives necli.core.models.prompts necli.core.models.provider_messages necli.core.models.providers necli.core.models.request necli.core.models.session necli.core.models.skills necli.core.models.streaming necli.core.models.subagents necli.core.models.telemetry necli.core.models.telegram necli.core.models.tools necli.core.models.usage necli.core.models.update necli.core.models.workspace necli.core.ports necli.core.ports.background necli.core.ports.cancellation necli.core.ports.desktop necli.core.ports.diagnostics necli.core.ports.events necli.core.ports.frontend_settings necli.core.ports.git necli.core.ports.hooks necli.core.ports.interaction necli.core.ports.memory necli.core.ports.model necli.core.ports.model_access necli.core.ports.onboarding necli.core.ports.permission necli.core.ports.plans necli.core.ports.pricing necli.core.ports.providers necli.core.ports.result_cache necli.core.ports.session necli.core.ports.session_notes necli.core.ports.settings necli.core.ports.skills necli.core.ports.subagents necli.core.ports.telemetry necli.core.ports.tokens necli.core.ports.tools necli.core.ports.update necli.core.ports.user_prompts necli.core.ports.telegram_pool necli.core.ports.workspace necli.core.models.agent_events necli.core.models.agent_exceptions necli.core.models.provider_definitions
""",
    "APPLICATION": """
necli.application necli.application.insights necli.application.autoprune_policy necli.application.agent.dependencies necli.application.agent.file_changes necli.application.agent.engine necli.application.agent.loop_kernel necli.application.agent.main_policies necli.application.agent.model_request necli.application.agent.requests  necli.application.context_pruner necli.application.conversation necli.application.diagnostics necli.application.frontend.contracts necli.application.frontend.dependencies necli.application.frontend.maintenance necli.application.frontend.runtime necli.application.frontend.session_service necli.application.history_mapper necli.application.integrations.service necli.application.maintenance.scheduler necli.application.memory necli.application.memory.cleanup necli.application.memory.extract necli.application.memory.service necli.application.model_access necli.application.model_helpers necli.application.model_images necli.application.model_invocation necli.application.model_routes necli.application.permissions.policy necli.application.planning necli.application.planning.service necli.application.presets necli.application.presets.service necli.application.presets.roles necli.application.prompts necli.application.prompts.assembler necli.application.prompts.builder necli.application.providers necli.application.providers.service necli.application.sessions necli.application.sessions.event_recorder necli.application.sessions.accounting necli.application.sessions.compression necli.application.sessions.service necli.application.sessions.session necli.application.sessions.transcript necli.application.skills necli.application.skills.service necli.application.tools.service necli.application.workspace_context necli.application.agent necli.application.agent.messages necli.application.agent.context necli.application.agent.executor necli.application.agent.headless_services necli.application.agent.interactive_lifecycle necli.application.agent.interactive_services necli.application.agent.lifecycle_operations necli.application.agent.main_lifecycle necli.application.agent.native_tool_stream necli.application.agent.project_stats necli.application.agent.runner necli.application.agent.runtime necli.application.agent.sanitizer necli.application.agent.stream necli.application.agent.stream_execution necli.application.agent.stream_parser necli.application.agent.stream_request necli.application.agent.streaming necli.application.agent.subagent_api necli.application.agent.subagents necli.application.agent.subagents.control necli.application.agent.subagents.roles necli.application.agent.subagents.contracts necli.application.agent.subagents.integration_review necli.application.agent.subagents.changes necli.application.agent.subagents.orchestrator necli.application.agent.subagents.scheduler necli.application.agent.telemetry necli.application.agent.turn necli.application.agent.working necli.application.agent.subagents.format necli.application.agent.subagents.specs necli.application.agent.subagents.activity necli.application.insights.schema necli.application.insights.metrics necli.application.insights.service necli.application.insights.sessions necli.application.tools.execution necli.application.tools.model_schemas necli.application.tools.tool_calls necli.application.prompts.context necli.application.prompts.helpers necli.application.telegram_pool
""",
    "INFRASTRUCTURE": """
necli.infrastructure.plugins
necli.infrastructure.tools.compress_history
necli.infrastructure.documents necli.infrastructure.documents.docx necli.infrastructure.documents.docx.api necli.infrastructure.documents.pptx necli.infrastructure.documents.pptx.api necli.infrastructure.documents.docx.models necli.infrastructure.documents.docx.generate necli.infrastructure.documents.docx.blank necli.infrastructure.documents.docx.notes necli.infrastructure.documents.docx.symbol_fonts necli.infrastructure.documents.docx.mathml necli.infrastructure.documents.docx.xml_utils necli.infrastructure.documents.docx.ink necli.infrastructure.documents.docx.patch necli.infrastructure.documents.docx.section necli.infrastructure.documents.docx.watermark necli.infrastructure.documents.docx.text_patch necli.infrastructure.documents.docx.sources necli.infrastructure.documents.docx.cli necli.infrastructure.documents.docx.protection necli.infrastructure.documents.docx.parse necli.infrastructure.documents.docx.scan necli.infrastructure.documents.docx.theme necli.infrastructure.documents.docx.chart necli.infrastructure.documents.pptx.models necli.infrastructure.documents.pptx.engine necli.infrastructure.documents.pptx.xmlutil necli.infrastructure.documents.pptx.render necli.infrastructure.documents.pptx.constants necli.infrastructure.documents.pptx.parser necli.infrastructure.documents.pptx.operations necli.infrastructure.documents.pptx.archive
necli.infrastructure.persistence.settings_store necli.infrastructure.persistence.telegram_pool necli.infrastructure.persistence.atomic necli.infrastructure.providers.base necli.infrastructure.providers._retry necli.infrastructure.providers.chatgpt necli.infrastructure.providers.chatgpt.auth necli.infrastructure.providers.chatgpt.discovery necli.infrastructure.providers.chatgpt.transport necli.infrastructure.providers.chatgpt.usage necli.infrastructure.providers.config necli.infrastructure.providers.model_catalog necli.infrastructure.providers.model_discovery necli.infrastructure.providers.model_gateway necli.infrastructure.providers.provider_admin necli.infrastructure.providers.provider_plugins necli.infrastructure.providers necli.infrastructure.providers.anthropic necli.infrastructure.providers.chatgpt_plugin necli.infrastructure.providers.compatible_discovery necli.infrastructure.providers.custom necli.infrastructure.providers.openai necli.infrastructure.providers.router necli.infrastructure.providers.registry necli.infrastructure.providers.router_provider necli.infrastructure.providers.stream_response necli.infrastructure.providers.tool_schemas necli.infrastructure.configuration necli.infrastructure.configuration._sync necli.infrastructure.configuration.autoprune necli.infrastructure.configuration.data_cleanup necli.infrastructure.configuration.display necli.infrastructure.configuration.frontmatter necli.infrastructure.configuration.logger necli.infrastructure.configuration.lsp necli.infrastructure.configuration.mcp necli.infrastructure.configuration.memory necli.infrastructure.configuration.paths necli.infrastructure.configuration.permissions necli.infrastructure.configuration.pinned necli.infrastructure necli.infrastructure.desktop necli.infrastructure.configuration.settings necli.infrastructure.configuration.frontend necli.infrastructure.configuration.ui necli.infrastructure.clipboard necli.infrastructure.latex necli.infrastructure.git necli.infrastructure.filesystem.policy necli.infrastructure.hooks necli.infrastructure.hooks.config necli.infrastructure.hooks.matcher necli.infrastructure.hooks.runner necli.infrastructure.hooks.runtime necli.infrastructure.hooks.schema necli.infrastructure.integrations.runtime necli.infrastructure.memory necli.infrastructure.memory.filesystem necli.infrastructure.observability.event_telemetry necli.infrastructure.observability.loguru_sink necli.infrastructure.observability.telemetry necli.infrastructure.persistence necli.infrastructure.persistence.plans necli.infrastructure.persistence.sessions necli.infrastructure.presets necli.infrastructure.presets.filesystem necli.infrastructure.providers.pricing necli.infrastructure.session.token_counter necli.infrastructure.tools necli.infrastructure.tools.catalog necli.infrastructure.tools.finish necli.infrastructure.tools.executor necli.infrastructure.skills necli.infrastructure.skills.filesystem necli.infrastructure.workspace necli.infrastructure.workspace.git necli.infrastructure.workspace.ranges necli.infrastructure.update necli.infrastructure.persistence.insights_report necli.infrastructure.filesystem necli.infrastructure.filesystem.watcher necli.infrastructure.subagents necli.infrastructure.subagents.progress necli.infrastructure.session necli.infrastructure.session.notes necli.infrastructure.session.tokens necli.infrastructure.persistence.user_prompts necli.infrastructure.tools.runtime.arg_validation necli.infrastructure.tools.files necli.infrastructure.tools.files.create_file necli.infrastructure.tools.files.docx_tool necli.infrastructure.tools.files.grep necli.infrastructure.tools.files.patch necli.infrastructure.tools.files.permission necli.infrastructure.tools.files.pptx_tool necli.infrastructure.tools.files.read necli.infrastructure.tools.lsp_client necli.infrastructure.tools.mcp_client necli.infrastructure.tools.memory_tool necli.infrastructure.tools.plan necli.infrastructure.tools.poll necli.infrastructure.tools.runtime necli.infrastructure.tools.runtime.background necli.infrastructure.tools.runtime.cancellation necli.infrastructure.tools.runtime.catalog necli.infrastructure.tools.runtime.expand_result necli.infrastructure.tools.runtime.result_cache necli.infrastructure.tools.shell necli.infrastructure.tools.skill_tool necli.infrastructure.tools.subagent necli.infrastructure.tools.tasks necli.infrastructure.tools.web necli.infrastructure.tools.web.web_fetch necli.infrastructure.tools.web.web_search
""",
    "INTERFACE_CLI": """
necli.interfaces.cli.commands.menus.plugins
necli.interfaces.cli necli.interfaces.cli.commands necli.interfaces.cli.commands.agent_presentation necli.interfaces.cli.commands.agent_queue necli.interfaces.cli.commands.definitions necli.interfaces.cli.commands.definitions.catalog necli.interfaces.cli.commands.definitions.contracts necli.interfaces.cli.commands.definitions.interactive necli.interfaces.cli.commands.definitions.registry necli.interfaces.cli.commands.definitions.session necli.interfaces.cli.commands.export necli.interfaces.cli.commands.helpers necli.interfaces.cli.commands.interactive necli.interfaces.cli.commands.terminal_input necli.interfaces.cli.commands.command_dispatch necli.interfaces.cli.commands.terminal_runtime necli.interfaces.cli.commands.maintenance_tasks necli.interfaces.cli.commands.mentor_review necli.interfaces.cli.commands.activity_display necli.interfaces.cli.commands.event_queue necli.interfaces.cli.commands.terminal_state necli.interfaces.cli.commands.git_status necli.interfaces.cli.commands.turn_execution necli.interfaces.cli.commands.mentor necli.interfaces.cli.commands.menus necli.interfaces.cli.commands.menus._editor necli.interfaces.cli.commands.menus._style necli.interfaces.cli.commands.menus.agents necli.interfaces.cli.commands.menus.api necli.interfaces.cli.commands.menus.autoprune necli.interfaces.cli.commands.menus.display necli.interfaces.cli.commands.menus.git necli.interfaces.cli.commands.menus.help necli.interfaces.cli.commands.menus.helpers necli.interfaces.cli.commands.menus.insights necli.interfaces.cli.commands.menus.insights_reports necli.interfaces.cli.commands.menus.lang necli.interfaces.cli.commands.menus.lsp necli.interfaces.cli.commands.menus.mcp necli.interfaces.cli.commands.menus.memory necli.interfaces.cli.commands.menus.notifications necli.interfaces.cli.commands.menus.params necli.interfaces.cli.commands.menus.permissions necli.interfaces.cli.commands.menus.prompt necli.interfaces.cli.commands.menus.proxy necli.interfaces.cli.commands.menus.routers necli.interfaces.cli.commands.menus.settings necli.interfaces.cli.commands.menus.skills necli.interfaces.cli.commands.menus.stats necli.interfaces.cli.commands.menus.telegram necli.interfaces.cli.commands.menus.themes necli.interfaces.cli.commands.menus.tools necli.interfaces.cli.commands.onboarding necli.interfaces.cli.commands.permission_policy necli.interfaces.cli.commands.permission_prompt necli.interfaces.cli.commands.poll_interaction necli.interfaces.cli.commands.registry necli.interfaces.cli.commands.slash necli.interfaces.cli.commands.slash_handler necli.interfaces.cli.commands.update_ui necli.interfaces.cli.ui necli.interfaces.cli.ui._filters necli.interfaces.cli.ui._keyreader necli.interfaces.cli.ui.agent necli.interfaces.cli.ui.agent.background_view necli.interfaces.cli.ui.agent.markdown necli.interfaces.cli.ui.agent.mentor_view necli.interfaces.cli.ui.agent.plan_view necli.interfaces.cli.ui.agent.presenter necli.interfaces.cli.ui.agent.projection necli.interfaces.cli.ui.agent.projection_context necli.interfaces.cli.ui.agent.render_store necli.interfaces.cli.ui.agent.renderer_primitives necli.interfaces.cli.ui.agent.shell_scope necli.interfaces.cli.ui.agent.replay necli.interfaces.cli.ui.agent.stream_blocks necli.interfaces.cli.ui.agent.stream_projection necli.interfaces.cli.ui.agent.stream_view necli.interfaces.cli.ui.agent.subagent_display necli.interfaces.cli.ui.agent.subagent_overlays necli.interfaces.cli.ui.agent.subagent_read_model necli.interfaces.cli.ui.agent.subagent_renderer necli.interfaces.cli.ui.agent.subagent_view necli.interfaces.cli.ui.agent.theme_preview necli.interfaces.cli.ui.agent.think_view necli.interfaces.cli.ui.agent.tool_read_model necli.interfaces.cli.ui.agent.tool_renderer necli.interfaces.cli.ui.agent.tool_view necli.interfaces.cli.ui.agent.working_view necli.interfaces.cli.ui.buffer_editing necli.interfaces.cli.ui.clipboard necli.interfaces.cli.ui.clipboard_copy necli.interfaces.cli.ui.completer necli.interfaces.cli.ui.configuration necli.interfaces.cli.ui.configuration.i18n necli.interfaces.cli.ui.configuration.legacy_read necli.interfaces.cli.ui.configuration.settings necli.interfaces.cli.ui.configuration.themes necli.interfaces.cli.ui.constants necli.interfaces.cli.ui.dependencies necli.interfaces.cli.ui.file_context necli.interfaces.cli.ui.focus necli.interfaces.cli.ui.formatting necli.interfaces.cli.ui.mascot_hooks necli.interfaces.cli.ui.mascot_phrases necli.interfaces.cli.ui.mascot_talk necli.interfaces.cli.ui.menu necli.interfaces.cli.ui.onboarding_standalone necli.interfaces.cli.ui.notifications necli.interfaces.cli.ui.overlay necli.interfaces.cli.ui.overlays necli.interfaces.cli.ui.poll necli.interfaces.cli.ui.prompt necli.interfaces.cli.ui.provider_usage necli.interfaces.cli.ui.rendering necli.interfaces.cli.ui.rows necli.interfaces.cli.ui.shell necli.interfaces.cli.ui.shell_contracts necli.interfaces.cli.ui.shell_keys necli.interfaces.cli.ui.shell_layout necli.interfaces.cli.ui.shell_output necli.interfaces.cli.ui.submissions necli.interfaces.cli.ui.syntax necli.interfaces.cli.ui.task_indicator necli.interfaces.cli.ui.terminal necli.interfaces.cli.ui.terminal_title necli.interfaces.cli.ui.text_layout necli.interfaces.cli.ui.text_styles
""",
    "INTERFACE_TELEGRAM": """
necli.interfaces.telegram necli.interfaces.telegram.background_views necli.interfaces.telegram.bridge necli.interfaces.telegram.callbacks necli.interfaces.telegram.commands necli.interfaces.telegram.constants necli.interfaces.telegram.credentials necli.interfaces.telegram.event_mirror necli.interfaces.telegram.input necli.interfaces.telegram.keyboards necli.interfaces.telegram.menu_helpers necli.interfaces.telegram.menu_state necli.interfaces.telegram.models_menu necli.interfaces.telegram.parameters necli.interfaces.telegram.permissions necli.interfaces.telegram.poll necli.interfaces.telegram.presenter necli.interfaces.telegram.projection necli.interfaces.telegram.provider_models necli.interfaces.telegram.providers necli.interfaces.telegram.routers_menu necli.interfaces.telegram.status necli.interfaces.telegram.subagent_views necli.interfaces.telegram.view_helpers necli.interfaces.telegram.remote_control
""",
    "INTERFACE_HEADLESS": "necli.interfaces.headless.command necli.interfaces.headless.bootstrap necli.interfaces.headless.presenter necli.interfaces.headless necli.interfaces.headless.projection",
    "INTERFACE_SHARED": "necli.resources.bundle.locales necli.resources.bundle.locales.en necli.resources.bundle.locales.ru necli.interfaces.shared.insights necli.interfaces.shared.insights.renderer necli.interfaces necli.interfaces.shared necli.interfaces.shared.localization necli.interfaces.shared.time necli.interfaces.shared.formatting",
    "COMPOSITION": """
necli.bootstrap necli.bootstrap.agent necli.bootstrap.run_tools necli.bootstrap.subagents necli.bootstrap.mentor necli.bootstrap.context_pruning necli.bootstrap.tool_registry necli.bootstrap.container necli.bootstrap.frontend necli.bootstrap.insights necli.bootstrap.settings_menu necli.bootstrap.terminal_shell necli.bootstrap.terminal_launcher necli.bootstrap.terminal_entry necli.bootstrap.terminal_root necli.bootstrap.telegram_frontend necli.bootstrap.terminal_actions necli.bootstrap.integrations necli.bootstrap.lifecycle necli.bootstrap.memory necli.bootstrap.model_access necli.bootstrap.model_invocation necli.bootstrap.model_routes necli.bootstrap.model_selection necli.bootstrap.observability necli.bootstrap.planning necli.bootstrap.presets necli.bootstrap.process necli.bootstrap.prompts necli.bootstrap.providers necli.bootstrap.session necli.bootstrap.skills necli.bootstrap.workspace necli.bootstrap.interactive_bootstrap
""",
    "RESOURCE": """
necli.resources necli.resources.prompts necli.resources.bundle necli.resources.prompts.insights necli.resources.prompts.memory necli.resources.prompts.mentor necli.resources.prompts.native necli.resources.prompts.notices necli.resources.prompts.session necli.resources.prompts.skills necli.resources.prompts.subagents
""",
    "LIBRARY": """
""",
    "ENTRYPOINT": "necli.cli necli.runtime necli.__main__",
}.items():
    for name in names.split():
        assert name not in OWNERS, f"Duplicate module ownership: {name}"
        OWNERS[name] = owner


PERMITTED = {
    "CORE": {"CORE"},
    "APPLICATION": {"CORE", "APPLICATION"},
    "INFRASTRUCTURE": {"CORE", "APPLICATION", "INFRASTRUCTURE", "LIBRARY"},
    "INTERFACE_CLI": {"CORE", "APPLICATION", "INTERFACE_CLI", "INTERFACE_SHARED", "RESOURCE"},
    "INTERFACE_TELEGRAM": {
        "CORE",
        "APPLICATION",
        "INTERFACE_TELEGRAM",
        "INTERFACE_SHARED",
        "RESOURCE",
    },
    "INTERFACE_HEADLESS": {
        "CORE",
        "APPLICATION",
        "INTERFACE_HEADLESS",
        "INTERFACE_SHARED",
        "RESOURCE",
    },
    "INTERFACE_SHARED": {"CORE", "APPLICATION", "INTERFACE_SHARED", "RESOURCE"},
    "RESOURCE": {"RESOURCE"},
    "LIBRARY": {"LIBRARY"},
    "COMPOSITION": set(OWNERS.values()),
    "ENTRYPOINT": {"ENTRYPOINT", "COMPOSITION", "CORE"},
}


def source_modules() -> dict[str, Path]:
    """Enumerate actual modules without importing production code"""
    root = Path(__file__).resolve().parents[2] / "src"
    modules = {}

    for path in sorted(root.rglob("*.py")):
        name = ".".join(path.relative_to(root).with_suffix("").parts)

        if name.endswith(".__init__"):
            name = name.removesuffix(".__init__")

        modules[name] = path

    return modules


def source_trees() -> tuple[dict[str, ast.Module], list[tuple[str, int, str]]]:
    """Parse every module and retain syntax failures as mandatory gate evidence"""
    trees = {}
    errors = []

    for module, path in source_modules().items():
        try:
            trees[module] = ast.parse(source=path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as error:
            errors.append((module, error.lineno, error.msg))

    return trees, errors


def import_targets(*, node: ast.AST, source: str, modules: dict[str, Path]) -> set[str]:
    """Resolve bases and real children including implicit package initialization"""
    candidates = set()

    if isinstance(node, ast.Import):
        candidates.update(alias.name for alias in node.names)
    elif isinstance(node, ast.ImportFrom):
        base = node.module or ""

        if node.level:
            package = source.split(".")

            if modules[source].name != "__init__.py":
                package = package[:-1]

            base = ".".join(package[: len(package) - node.level + 1] + base.split("."))
            base = base.strip(".")

        candidates.add(base)

        for alias in node.names:
            child = f"{base}.{alias.name}"

            if child in modules:
                candidates.add(child)

    targets = set(candidates)

    for candidate in candidates:
        parts = candidate.split(".")

        for length in range(1, len(parts)):
            parent = ".".join(parts[:length])

            if parent in modules:
                targets.add(parent)

    return targets


def graph() -> dict[str, set[str]]:
    """Build exact dependencies from all AST import statements"""
    modules = source_modules()
    edges = {name: set() for name in modules}

    trees, _errors = source_trees()

    for name, tree in trees.items():
        for node in ast.walk(node=tree):
            edges[name].update(import_targets(node=node, source=name, modules=modules))

        edges[name].discard(name)

    return edges


def forbidden_edges(*, edges: dict[str, set[str]]) -> list[tuple[str, str, str]]:
    """Report prohibited logical dependencies and nonstandard core or application imports"""
    _trees, errors = source_trees()
    violations = [
        (module, f"line {line}", f"syntax error: {message}") for module, line, message in errors
    ]
    modules = source_modules()

    for source, targets in sorted(edges.items()):
        owner = OWNERS.get(source)

        if owner is None:
            violations.append((source, "", "unmapped source"))
            continue

        for target in sorted(targets):
            target_owner = OWNERS.get(target)

            if target in modules:
                if target_owner not in PERMITTED[owner]:
                    violations.append((source, target, f"{owner}->{target_owner}"))

            elif any(name.startswith(f"{target}.") for name in modules):
                continue

            elif target.split(".")[0] in {name.split(".")[0] for name in modules}:
                violations.append((source, target, "missing internal module"))

            elif target.split(".")[0] not in sys.stdlib_module_names:
                if owner in {"CORE", "APPLICATION", "RESOURCE", "INTERFACE_SHARED"}:
                    violations.append((source, target, f"{owner}->external"))
                elif owner.startswith("INTERFACE_") and target.split(".")[0] not in {
                    "rich",
                    "prompt_toolkit",
                    "aiogram",
                    "wcwidth",
                    "pygments",
                    "pyperclip",
                    "click",
                    "chatgpt_md_converter",
                }:
                    violations.append((source, target, f"{owner}->nonpresentation external"))

    return violations


def logical_package(*, module: str) -> str:
    """Resolve subsystem identity for SCC checks without conflating package aggregates"""
    owner = OWNERS.get(module, "UNMAPPED")

    if owner.startswith("INTERFACE_"):
        return owner

    if module.startswith(
        ("necli.application.agent.subagents", "necli.infrastructure.tools.subagent")
    ):
        return "subagents"

    if module.startswith("necli.application."):
        return module.split(".")[2]

    if module.startswith("necli.bootstrap."):
        return "composition"

    if module.startswith("necli.infrastructure."):
        return module.split(".")[2]

    return module.split(".")[0]


def components(*, edges: dict[str, set[str]]) -> list[list[str]]:
    """Find exact module cycles without constructing an aggregated package graph"""
    indices = {}
    low = {}
    stack = []
    active = set()
    result = []

    def visit(*, vertex: str) -> None:
        """Traverse one module and close its strongly connected component"""
        indices[vertex] = len(indices)
        low[vertex] = indices[vertex]
        stack.append(vertex)
        active.add(vertex)

        for target in sorted(edges[vertex]):
            if target not in edges:
                continue

            if target not in indices:
                visit(vertex=target)
                low[vertex] = min(low[vertex], low[target])
            elif target in active:
                low[vertex] = min(low[vertex], indices[target])

        if low[vertex] == indices[vertex]:
            group = []

            while True:
                member = stack.pop()
                active.remove(member)
                group.append(member)

                if member == vertex:
                    break

            if len(group) > 1:
                result.append(sorted(group))

    for vertex in sorted(edges):
        if vertex not in indices:
            visit(vertex=vertex)

    return result


def locator_evidence() -> list[tuple[str, int, str, str]]:
    """Report locator uses with aliases resolved and definitions excluded"""
    evidence = []

    def prohibited(*, name: str) -> bool:
        """Recognize frozen forbidden locator names and service getter or setter patterns"""
        return (
            name
            in {
                "get_provider_service",
                "get_tool_registry",
                "use_tool_registry",
                "get_api_session",
                "DEFAULT_BACKGROUND_SUPERVISOR",
            }
            or name.endswith("_anywhere")
            or (name.startswith(("get_", "set_")) and name.endswith("_service"))
        )

    trees, errors = source_trees()
    evidence.extend((module, line, message, "syntax_error") for module, line, message in errors)

    for module, tree in trees.items():
        aliases = {}

        for node in ast.walk(node=tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    aliases[alias.asname or alias.name] = alias.name

                    if prohibited(name=alias.name):
                        evidence.append((module, node.lineno, alias.name, "import"))

        for node in ast.walk(node=tree):
            if isinstance(node, ast.Call):
                function = node.func
                name = ""

                if isinstance(function, ast.Name):
                    name = aliases.get(function.id, function.id)
                elif isinstance(function, ast.Attribute):
                    name = function.attr

                if prohibited(name=name):
                    evidence.append((module, node.lineno, name, "call"))

            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                name = aliases.get(node.id, node.id)

                if prohibited(name=name):
                    evidence.append((module, node.lineno, name, "reference"))
            elif isinstance(node, ast.Attribute) and prohibited(name=node.attr):
                evidence.append((module, node.lineno, node.attr, "reference"))

    return evidence


def bypass_evidence() -> list[tuple[str, int, str]]:
    """Report lazy imports, dynamic loading, module aliases and module attribute hooks"""
    evidence = []

    modules = source_modules()

    trees, errors = source_trees()
    evidence.extend((module, line, f"syntax error: {message}") for module, line, message in errors)

    for module, tree in trees.items():
        parents = {
            child: node for node in ast.walk(node=tree) for child in ast.iter_child_nodes(node=node)
        }
        dynamic_aliases = {
            alias.asname or alias.name
            for node in ast.walk(node=tree)
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "importlib"
            for alias in node.names
            if alias.name
            in {"import_module", "spec_from_file_location", "module_from_spec", "exec_module"}
        }

        for node in ast.walk(node=tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                ancestor = parents.get(node)

                while ancestor is not None:
                    if isinstance(ancestor, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if not (
                            module == "necli.bootstrap.terminal_root"
                            and ancestor.name == "make_telegram_frontend"
                            and isinstance(node, ast.ImportFrom)
                            and node.level == 0
                            and node.module == "necli.bootstrap.telegram_frontend"
                            and len(node.names) == 1
                            and node.names[0].name == "create_telegram_frontend"
                            and node.names[0].asname is None
                        ):
                            evidence.append((module, node.lineno, "lazy import"))

                        break

                    ancestor = parents.get(ancestor)

                targets = import_targets(node=node, source=module, modules=modules)

                if any(name.split(".")[0] == "importlib" for name in targets):
                    evidence.append((module, node.lineno, "dynamic import infrastructure"))

            if isinstance(node, ast.Call):
                if (
                    isinstance(node.func, ast.Name)
                    and node.func.id in {"__import__", "eval", "exec"} | dynamic_aliases
                ):
                    evidence.append((module, node.lineno, "dynamic code or import"))
                elif isinstance(node.func, ast.Attribute) and node.func.attr in {
                    "import_module",
                    "spec_from_file_location",
                    "module_from_spec",
                    "exec_module",
                }:
                    evidence.append((module, node.lineno, "dynamic module loading"))

            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete)):
                for child in ast.walk(node=node):
                    if isinstance(child, ast.Attribute) and child.attr == "modules":
                        evidence.append((module, node.lineno, "module alias mutation"))
                        break

            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == "__getattr__"
                and parents.get(node) is tree
            ):
                evidence.append((module, node.lineno, "module attribute hook"))

    return evidence


def static_report() -> dict:
    """Return exact static evidence and explicit section nineteen zero counters"""
    snapshot_before = {
        module: sha256(string=path.read_bytes()).hexdigest()
        for module, path in source_modules().items()
    }
    edges = graph()
    forbidden = forbidden_edges(edges=edges)
    locators = locator_evidence()
    counts = Counter(reason for source, target, reason in forbidden)
    zeroes = {
        "interfaces_to_composition_getters": sum(
            OWNERS.get(module, "").startswith("INTERFACE_")
            and kind == "call"
            and name.startswith("get_")
            and name.endswith("_service")
            for module, line, name, kind in locators
        ),
        "canonical_default_background_references": sum(
            name == "DEFAULT_BACKGROUND_SUPERVISOR" and kind == "reference"
            for module, line, name, kind in locators
        ),
    }

    for label, predicate in {
        "application_to_cli": lambda s, t: (
            OWNERS.get(s) == "APPLICATION" and OWNERS.get(t) == "INTERFACE_CLI"
        ),
        "application_to_telegram": lambda s, t: (
            OWNERS.get(s) == "APPLICATION" and OWNERS.get(t) == "INTERFACE_TELEGRAM"
        ),
        "application_to_composition": lambda s, t: (
            OWNERS.get(s) == "APPLICATION" and OWNERS.get(t) == "COMPOSITION"
        ),
        "application_to_provider_infra": lambda s, t: (
            OWNERS.get(s) == "APPLICATION"
            and OWNERS.get(t) == "INFRASTRUCTURE"
            and t.startswith("necli.infrastructure.providers")
        ),
        "application_to_infra": lambda s, t: (
            OWNERS.get(s) == "APPLICATION" and OWNERS.get(t) == "INFRASTRUCTURE"
        ),
        "application_to_logger": lambda s, t: (
            OWNERS.get(s) == "APPLICATION" and t == "necli.infrastructure.configuration.logger"
        ),
        "telegram_to_cli": lambda s, t: (
            OWNERS.get(s) == "INTERFACE_TELEGRAM" and OWNERS.get(t) == "INTERFACE_CLI"
        ),
        "headless_to_cli": lambda s, t: (
            OWNERS.get(s) == "INTERFACE_HEADLESS" and OWNERS.get(t) == "INTERFACE_CLI"
        ),
        "interfaces_to_provider_infra": lambda s, t: (
            OWNERS.get(s, "").startswith("INTERFACE_")
            and OWNERS.get(t) == "INFRASTRUCTURE"
            and t.startswith("necli.infrastructure.providers")
        ),
        "interfaces_to_registry": lambda s, t: (
            OWNERS.get(s, "").startswith("INTERFACE_")
            and t == "necli.infrastructure.tools.runtime.catalog"
        ),
    }.items():
        zeroes[label] = sum(
            predicate(source, target) for source, targets in edges.items() for target in targets
        )

    special_cases = []

    trees, errors = source_trees()

    for module, tree in trees.items():
        owner = OWNERS.get(module, "")

        for node in ast.walk(node=tree):
            if not isinstance(node, (ast.If, ast.IfExp)):
                continue

            for comparison in ast.walk(node=node.test):
                if not isinstance(comparison, ast.Compare):
                    continue

                identifiers = {
                    part.id for part in ast.walk(node=comparison) if isinstance(part, ast.Name)
                }
                identifiers.update(
                    part.attr
                    for part in ast.walk(node=comparison)
                    if isinstance(part, ast.Attribute)
                )
                strings = [
                    part.value
                    for part in ast.walk(node=comparison)
                    if isinstance(part, ast.Constant) and isinstance(part.value, str)
                ]

                if not strings:
                    continue

                if owner == "APPLICATION" and "tool_name" in identifiers:
                    special_cases.append(
                        (module, comparison.lineno, "application_tool_name", strings)
                    )

                if owner.startswith("INTERFACE_") and identifiers & {
                    "provider",
                    "provider_id",
                    "provider_type",
                    "api_format",
                }:
                    special_cases.append(
                        (module, comparison.lineno, "frontend_provider_identity", strings)
                    )

    zeroes["application_tool_name_special_cases"] = sum(
        kind == "application_tool_name" for module, line, kind, strings in special_cases
    )
    zeroes["frontend_provider_identity_special_cases"] = sum(
        kind == "frontend_provider_identity" for module, line, kind, strings in special_cases
    )
    unmapped = sorted(set(edges) - set(OWNERS))
    stale = sorted(set(OWNERS) - set(edges))
    zeroes["unmapped_modules"] = len(unmapped)
    zeroes["stale_ownership_entries"] = len(stale)
    bypasses = bypass_evidence()
    snapshot_after = {
        module: sha256(string=path.read_bytes()).hexdigest()
        for module, path in source_modules().items()
    }
    changed_during_report = sorted(
        module
        for module in set(snapshot_before) | set(snapshot_after)
        if snapshot_before.get(module) != snapshot_after.get(module)
    )

    return {
        "source_sha256": snapshot_before,
        "changed_during_report": changed_during_report,
        "syntax_errors": errors,
        "parsed_modules": len(trees),
        "unmapped_modules": unmapped,
        "stale_ownership_entries": stale,
        "static_counts_complete": not changed_during_report
        and not errors
        and not unmapped
        and not stale
        and not any("syntax error" in reason for source, target, reason in forbidden)
        and not any(kind == "syntax_error" for module, line, name, kind in locators),
        "special_cases": special_cases,
        "modules": len(edges),
        "forbidden_edge_count": len(forbidden),
        "forbidden_edges": forbidden,
        "edge_categories": dict(counts),
        "zeroes": zeroes,
        "locator_counts": dict(
            Counter(name for module, line, name, kind in locators if kind == "call")
        ),
        "locator_evidence": locators,
        "cycles": components(edges=edges),
        "bypasses": bypasses,
        "scout_baseline": SCOUT_BASELINE,
    }
