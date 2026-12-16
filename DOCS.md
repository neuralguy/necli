# necli: technical documentation

`DOCS.md` is the technical reference for **how the current necli implementation is organized and works**. It is intended for maintainers, contributors, and coding agents who need to find the owner of a feature, understand its runtime behavior, or modify it without breaking architectural boundaries. File names and package boundaries below refer to the supplied post-refactor source snapshot, not the older `agent/`, `apis/`, `commands/`, and `ui/` layout.

Use [README.md](README.md) for installation and a short introduction. This reference documents implementation, not a guarantee that optional integrations work without their external dependencies. The release branch contains the application and installation files. For tests and contribution instructions, use the `dev` branch and consult its `AGENTS.md`

## Contents

1. [Project file inventory](#1-project-file-inventory)
2. [Architecture](#2-architecture)
3. [Installation, launch, and entry points](#3-installation-launch-and-entry-points)
4. [Runtime data, configuration, and paths](#4-runtime-data-configuration-and-paths)
5. [Model providers, authentication, and routing](#5-model-providers-authentication-and-routing)
6. [Agent execution, streaming, and events](#6-agent-execution-streaming-and-events)
7. [Tool system](#7-tool-system)
8. [Modes, plans, and permissions](#8-modes-plans-and-permissions)
9. [Subagents and swarm orchestration](#9-subagents-and-swarm-orchestration)
10. [Sessions, history, context, and usage](#10-sessions-history-context-and-usage)
11. [Skills, agent presets, and prompts](#11-skills-agent-presets-and-prompts)
12. [Terminal interface and commands](#12-terminal-interface-and-commands)
13. [Telegram bridge](#13-telegram-bridge)
14. [MCP and LSP](#14-mcp-and-lsp)
15. [Native document engines](#15-native-document-engines)
16. [Additional workflows](#16-additional-workflows)
17. [Logging, diagnostics, and troubleshooting](#17-logging-diagnostics-and-troubleshooting)
18. [Development, architecture checks, and tests](#18-development-architecture-checks-and-tests)
19. [Extension recipes and contributor guidance](#19-extension-recipes-and-contributor-guidance)
20. [Boundaries and known limitations](#20-boundaries-and-known-limitations)
21. [Reference index](#21-reference-index)

## 1. Project file inventory

This guide lists key source files, resources, and test groups. It is not an exhaustive file inventory. All paths under **Application packages**, **Bootstrap**, **Core**, **Infrastructure**, **Interfaces**, and **Resources** are relative to `src/necli/`. All paths under **Tests** are relative to `tests/`

### 1.1 Repository root and entry points

- `README.md` — user-facing introduction, launch examples, and feature overview
- `DOCS.md` — this architecture and implementation reference
- `AGENTS.md` — instructions for agents and contributors working on the code
- `src/necli/__init__.py` — top-level package initialization
- `src/necli/__main__.py` — `python -m necli` entry point
- `src/necli/cli.py` — Click command group and lightweight CLI entry point
- `src/necli/runtime.py` — full runtime process entry point
- `src/necli/workflow.py` — public Python SDK for Swarm workflows

### 1.2 Application packages

These files own workflows and policies, independent of concrete HTTP clients, filesystem repositories, and terminal widgets.

- **`application/`** — context pruning, conversation and model services: `__init__.py`, `autoprune_policy.py`, `context_pruner.py`, `conversation.py`, `diagnostics.py`, `history_mapper.py`, `model_access.py`, `model_helpers.py`, `model_images.py`, `model_invocation.py`, `model_request_scope.py`, `model_routes.py`, `workspace_context.py`
- **`application/agent/`** — agent turn ownership, streaming, execution and lifecycle: `__init__.py`, `context.py`, `dependencies.py`, `engine.py`, `executor.py`, `file_changes.py`, `headless_services.py`, `interactive_lifecycle.py`, `interactive_services.py`, `lifecycle_operations.py`, `loop_kernel.py`, `main_lifecycle.py`, `main_policies.py`, `messages.py`, `model_request.py`, `native_tool_stream.py`, `project_stats.py`, `requests.py`, `runner.py`, `runtime.py`, `sanitizer.py`, `stream.py`, `stream_execution.py`, `stream_parser.py`, `stream_request.py`, `streaming.py`, `subagent_api.py`, `telemetry.py`, `turn.py`, `working.py`
- **`application/agent/subagents/`** — task execution graph, role capabilities, answer contracts, change reports and integration review: `__init__.py`, `changes.py`, `contracts.py`, `control.py`, `format.py`, `integration_review.py`, `orchestrator.py`, `roles.py`, `scheduler.py`, `specs.py`, `activity.py`
- **`application/frontend/`** — frontend-facing application services, contracts and maintenance: `contracts.py`, `dependencies.py`, `maintenance.py`, `runtime.py`, `session_service.py`
- **`application/insights/`** — session analytics and report generation: `__init__.py`, `metrics.py`, `schema.py`, `service.py`, `sessions.py`
- **`application/integrations/`** — integration workflows: `service.py`
- **`application/maintenance/`** — background maintenance scheduling: `scheduler.py`
- **`application/permissions/`** — permission decision policy: `policy.py`
- **`application/planning/`** — plan lifecycle and updates: `__init__.py`, `service.py`
- **`application/presets/`** — agent-preset management and role contracts: `__init__.py`, `roles.py`, `service.py`
- **`application/prompts/`** — system prompt and context assembly: `__init__.py`, `assembler.py`, `builder.py`, `context.py`, `helpers.py`
- **`application/providers/`** — provider administration and coordination: `__init__.py`, `service.py`
- **`application/sessions/`** — sessions, transcript recording, compression and accounting: `__init__.py`, `accounting.py`, `compression.py`, `event_recorder.py`, `service.py`, `session.py`, `transcript.py`
- **`application/skills/`** — skill activation and mode-specific instructions: `__init__.py`, `service.py`
- **`application/tools/`** — tool execution services and model-facing schema projection: `execution.py`, `model_schemas.py`, `service.py`, `tool_calls.py`

### 1.3 Bootstrap

`bootstrap/` is the dependency composition layer. Its factories supply concrete implementations to the application, initialize frontends and control lifetime; they are not domain services.

- **`bootstrap/`** — `__init__.py`, `container.py`, `context_pruning.py`, `frontend.py`, `headless_root.py`, `insights.py`, `integrations.py`, `interactive_bootstrap.py`, `lifecycle.py`, `mentor.py`, `model_invocation.py`, `model_routes.py`, `model_selection.py`, `observability.py`, `planning.py`, `presets.py`, `process.py`, `prompts.py`, `providers.py`, `run_tools.py`, `session.py`, `settings_menu.py`, `skills.py`, `subagents.py`, `telegram_frontend.py`, `telegram_root.py`, `terminal_actions.py`, `terminal_entry.py`, `terminal_launcher.py`, `terminal_root.py`, `terminal_shell.py`, `tool_registry.py`, `workspace.py`

### 1.4 Core models and ports

`core/models/` contains data and event types crossing package boundaries. `core/ports/` contains abstract contracts that are satisfied by adapters. `core/` itself contains small shared parsing/mapping utilities.

- **`core/`** — `__init__.py`, `json_parser.py`, `model_mapper.py`
- **`core/models/`** — `__init__.py`, `agent.py`, `agent_events.py`, `agent_exceptions.py`, `archive.py`, `background.py`, `constants.py`, `desktop.py`, `effects.py`, `events.py`, `filesystem.py`, `git.py`, `interaction.py`, `messages.py`, `mode.py`, `permission.py`, `planning.py`, `primitives.py`, `prompts.py`, `provider_definitions.py`, `provider_messages.py`, `providers.py`, `request.py`, `session.py`, `skills.py`, `streaming.py`, `subagents.py`, `telegram.py`, `telemetry.py`, `tools.py`, `update.py`, `usage.py`, `workspace.py`
- **`core/ports/`** — `__init__.py`, `background.py`, `cancellation.py`, `desktop.py`, `diagnostics.py`, `events.py`, `frontend_settings.py`, `git.py`, `hooks.py`, `interaction.py`, `model.py`, `model_access.py`, `onboarding.py`, `permission.py`, `plans.py`, `pricing.py`, `providers.py`, `result_cache.py`, `session.py`, `session_notes.py`, `settings.py`, `skills.py`, `subagents.py`, `telemetry.py`, `tokens.py`, `tools.py`, `telegram_pool.py`, `update.py`, `user_prompts.py`, `workspace.py`

### 1.5 Infrastructure packages

These directories contain concrete integrations, storage implementations, external effects, provider transports, tool handlers and office-format internals.

- **`infrastructure/`** — `__init__.py`, `clipboard.py`, `desktop.py`, `git.py`, `latex.py`, `update.py`; shared OS, Git, clipboard and update adapters
- **`infrastructure/configuration/`** — `__init__.py`, `_sync.py`, `autoprune.py`, `data_cleanup.py`, `display.py`, `frontend.py`, `frontmatter.py`, `logger.py`, `lsp.py`, `mcp.py`, `paths.py`, `permissions.py`, `pinned.py`, `settings.py`, `ui.py`; configuration access, UI defaults and cleanup
- **`infrastructure/documents/`** — `__init__.py`; document engine package
- **`infrastructure/documents/docx/`** — `__init__.py`, `api.py`, `blank.py`, `chart.py`, `chart_edit.py`, `chart_format.py`, `cli.py`, `generate.py`, `ink.py`, `mathml.py`, `models.py`, `notes.py`, `parse.py`, `patch.py`, `protection.py`, `scan.py`, `section.py`, `sources.py`, `symbol_fonts.py`, `table_format.py`, `table_layout.py`, `table_structure.py`, `text_patch.py`, `theme.py`, `watermark.py`, `xml_utils.py`; OOXML Word parsing, creation and targeted editing
- **`infrastructure/filesystem/`** — `__init__.py`, `images.py`, `policy.py`, `watcher.py`; file-selection policy, provider image loading and change tracking
- **`infrastructure/hooks/`** — `__init__.py`, `config.py`, `matcher.py`, `runner.py`, `runtime.py`, `schema.py`; hook definitions, matching and execution
- **`infrastructure/integrations/`** — `runtime.py`; external integration lifecycle
- **`infrastructure/observability/`** — `event_telemetry.py`, `loguru_sink.py`, `telemetry.py`; diagnostics and logging adapters
- **`infrastructure/persistence/`** — `__init__.py`, `atomic.py`, `insights_report.py`, `plans.py`, `session_journal.py`, `session_payloads.py`, `sessions.py`, `settings_store.py`, `user_prompts.py`; on-disk state and atomic updates
- **`infrastructure/presets/`** — `__init__.py`, `filesystem.py`; agent-preset repository
- **`infrastructure/providers/`** — `__init__.py`, `_retry.py`, `anthropic.py`, `base.py`, `chatgpt_plugin.py`, `compatible_discovery.py`, `config.py`, `custom.py`, `groq_transcription.py`, `model_catalog.py`, `model_discovery.py`, `model_gateway.py`, `openai.py`, `pricing.py`, `provider_admin.py`, `provider_plugins.py`, `registry.py`, `router.py`, `router_provider.py`, `stream_response.py`, `tool_schemas.py`; provider APIs, catalogs, plugins, retries and model routers
- **`infrastructure/providers/chatgpt/`** — `__init__.py`, `auth.py`, `discovery.py`, `transport.py`, `usage.py`; OAuth flow, model discovery and subscription transport
- **`infrastructure/session/`** — `__init__.py`, `notes.py`, `token_counter.py`, `tokens.py`; token counting and notes
- **`infrastructure/skills/`** — `__init__.py`, `filesystem.py`; skill repository
- **`infrastructure/subagents/`** — `__init__.py`, `progress.py`; subagent progress integration
- **`infrastructure/tools/`** — `__init__.py`, `catalog.py`, `executor.py`, `lsp_client.py`, `mcp_client.py`, `mcp_search.py`, `plan.py`, `poll.py`, `finish.py`, `search_sessions.py`, `shell.py`, `skill_tool.py`, `subagent.py`, `tasks.py`; built-in handlers, dynamic integrations and execution adapters
- **`infrastructure/tools/files/`** — `__init__.py`, `create_file.py`, `docx_tool.py`, `grep.py`, `patch.py`, `permission.py`, `read.py`; file and document tools
- **`infrastructure/tools/runtime/`** — `__init__.py`, `arg_validation.py`, `background.py`, `cancellation.py`, `catalog.py`, `expand_result.py`, `result_cache.py`; tool registry, validation, cancellation and background services
- **`infrastructure/tools/web/`** — `__init__.py`, `web_fetch.py`, `web_search.py`; web search and page fetching
- **`infrastructure/workspace/`** — `__init__.py`, `git.py`, `ranges.py`; Git worktree and isolated-workspace management

### 1.6 Interface packages

`interfaces/` contains user-facing input and output adapters. CLI widgets and Telegram event handlers are not part of the application or core

Submitted prompts use `colors.bg_input` across the full terminal width, including every wrapped text row, one blank row above the text and the timestamp row below it. One unstyled blank row separates the submitted prompt from the dynamic output area. The signature theme uses a lighter input surface without changing code backgrounds

- **`interfaces/`** — `__init__.py`; interface package
- **`interfaces/cli/`** — `__init__.py`; terminal frontend package
- **`interfaces/cli/commands/`** — `__init__.py`, `activity_display.py`, `agent_presentation.py`, `command_dispatch.py`, `event_queue.py`, `export.py`, `git_status.py`, `helpers.py`, `interactive.py`, `maintenance_tasks.py`, `mentor.py`, `mentor_review.py`, `onboarding.py`, `permission_policy.py`, `permission_prompt.py`, `poll_interaction.py`, `registry.py`, `slash.py`, `slash_handler.py`, `terminal_input.py`, `terminal_runtime.py`, `terminal_state.py`, `turn_execution.py`, `update_ui.py`; interactive command routing and run control
- **`interfaces/cli/commands/definitions/`** — `__init__.py`, `catalog.py`, `contracts.py`, `interactive.py`, `registry.py`, `session.py`; slash-command declarations and dispatch contracts
- **`interfaces/cli/commands/menus/`** — `__init__.py`, `_editor.py`, `_style.py`, `agents.py`, `api.py`, `autoprune.py`, `display.py`, `git.py`, `help.py`, `helpers.py`, `insights.py`, `insights_reports.py`, `lang.py`, `lsp.py`, `mcp.py`, `notifications.py`, `params.py`, `permissions.py`, `prompt.py`, `proxy.py`, `routers.py`, `settings.py`, `skills.py`, `stats.py`, `telegram.py`, `themes.py`, `tools.py`; terminal menus and settings dialogs
- **`interfaces/cli/ui/`** — `__init__.py`, `_filters.py`, `_keyreader.py`, `buffer_editing.py`, `clipboard.py`, `clipboard_copy.py`, `completer.py`, `constants.py`, `dependencies.py`, `file_context.py`, `focus.py`, `formatting.py`, `mascot_hooks.py`, `mascot_phrases.py`, `mascot_talk.py`, `menu.py`, `notifications.py`, `onboarding_standalone.py`, `overlay.py`, `overlays.py`, `poll.py`, `prompt.py`, `provider_usage.py`, `rendering.py`, `rows.py`, `shell.py`, `shell_contracts.py`, `shell_keys.py`, `shell_layout.py`, `shell_output.py`, `submissions.py`, `syntax.py`, `task_indicator.py`, `terminal.py`, `terminal_title.py`, `text_layout.py`, `text_styles.py`; prompt_toolkit shell, input and layout
- **`interfaces/cli/ui/agent/`** — `__init__.py`, `background_view.py`, `markdown.py`, `mentor_view.py`, `plan_view.py`, `presenter.py`, `projection.py`, `projection_context.py`, `render_store.py`, `renderer_primitives.py`, `replay.py`, `shell_scope.py`, `stream_blocks.py`, `stream_projection.py`, `stream_view.py`, `subagent_display.py`, `subagent_overlays.py`, `subagent_read_model.py`, `subagent_renderer.py`, `subagent_view.py`, `theme_preview.py`, `think_view.py`, `tool_read_model.py`, `tool_renderer.py`, `tool_view.py`, `working_view.py`; typed-event rendering, transcript replay and live panels
- **`interfaces/cli/ui/configuration/`** — `__init__.py`, `i18n.py`, `legacy_read.py`, `settings.py`, `themes.py`; UI localization, themes and view settings
- **`interfaces/headless/`** — `__init__.py`, `bootstrap.py`, `command.py`, `presenter.py`, `projection.py`, `server.py`; non-interactive execution, HTTP serving, and output
- **`interfaces/shared/`** — `__init__.py`, `agent_queue.py`, `formatting.py`, `localization.py`, `time.py`; shared submission queue and presentation helpers
- **`interfaces/shared/insights/`** — `__init__.py`, `renderer.py`; HTML insights presentation
- **`interfaces/shared/insights/static/`** — `report.css`, `report.js`; report assets
- **`interfaces/shared/insights/templates/`** — `report.html`; report template
- **`interfaces/telegram/`** — `__init__.py`, `background_views.py`, `bridge.py`, `callbacks.py`, `command.py`, `commands.py`, `constants.py`, `credentials.py`, `event_mirror.py`, `input.py`, `keyboards.py`, `menu_helpers.py`, `menu_state.py`, `models_menu.py`, `parameters.py`, `permissions.py`, `poll.py`, `presenter.py`, `projection.py`, `provider_models.py`, `providers.py`, `remote_control.py`, `routers_menu.py`, `session.py`, `session_history.py`, `sessions_menu.py`, `status.py`, `subagent_views.py`, `view_helpers.py`; standalone session, bot controls, interactive menus, event projection and remote desktop

### 1.7 Bundled resources

These files are packaged content, not runtime state; user-owned versions of prompts, skills, and presets are stored under the runtime data root.

- **`resources/`** — `__init__.py`
- **`resources/bundle/`** — `__init__.py`
- **`resources/bundle/agents/scout/`**, **`implement/`**, **`verify/`**, **`merge/`** — fixed role prompts in `AGENT.md`
- **`resources/bundle/locales/`** — `__init__.py`, `en.py`, `ru.py`
- **`resources/bundle/skills/docx-mastery/`** — `SKILL.md`
- **`resources/bundle/skills/theme-design/`** — skill, `afterglow.toml` two-variant palette example, and `REFERENCES.md`
- **`resources/bundle/ui/`** — shared `base.toml` and the `necli`, `moss-paper`, and `observatory` themes under `themes/`
- **`resources/bundle/skills/pptx-mastery/`** — skill, reference guides, and editable examples
- **`resources/prompts/`** — `__init__.py`, `base.py`, `insights.py`, `mentor.py`, `session.py`, `skills.py`, `subagents.py`

### 1.8 Test suite

The test tree is organized by runtime area and test purpose. `tests/markers.py` defines semantic and slow-test classification rules, and `tests/conftest.py` applies the markers. Top-level modules also cover cross-cutting features such as installation, plugins, and terminal math

- **`tests/agent/` and `tests/application/agent/`** — Agent turns, streaming, tool execution, lifecycle, delegation, and application engine behavior
- **`tests/agent/subagents/`** — Subagent orchestration, worktree isolation, merge and handoff workflows, contracts, cleanup, and presentation
- **`tests/apis/`** — Provider transports, registry ownership, discovery, management, authentication, model capabilities, and message handling
- **`tests/application/`** — Application workflows, service boundaries, sessions, prompts, and maintenance
- **`tests/architecture/`** — Runtime composition, service boundaries, and cross-layer behavior
- **`tests/commands/`, `tests/composition/`, and `tests/integration/`** — CLI behavior, dependency composition, cross-component workflows, subprocesses, and end-to-end scenarios
- **`tests/config/`, `tests/core/`, and `tests/infrastructure/`** — Configuration, domain contracts, adapters, and workspace behavior
- **`tests/insights/`, `tests/prompts/`, `tests/session/`, `tests/telegram/`, `tests/tools/`, and `tests/ui/`** — Feature-specific workflows and user-facing behavior
- **`tests/live/`** — Explicitly enabled tests against external services

- **Agent and subagent tests** — Turn execution, streaming, tool rounds, delegation, worktree isolation, merge and handoff workflows, contracts, cleanup, and presentation
- **API tests** — Provider transports and management, discovery, registry ownership, authentication, model capabilities, LSP diagnostics, SSE recovery, and message handling
- **Application, architecture, and composition tests** — Application services, dependency ownership, import closure, CLI composition, and runtime entry points
- **Command and integration tests** — Interactive and headless commands, subprocesses, terminal behavior, and cross-component workflows
- **Configuration, core, and infrastructure tests** — Settings, domain contracts, adapters, and workspace behavior
- **Feature tests** — Insights, prompts, sessions, Telegram, tools, and UI
- **Live tests** — Explicitly enabled tests against external services

Tests are grouped by subsystem and behavior, with marker classification maintained in `tests/markers.py`. Shared helpers live in the modules that own the behavior under test.

## 2. Architecture

### 2.1 Layer boundaries and responsibilities

The application uses **one shared agent engine** for the terminal, Telegram and CI. Frontends provide input and render typed events; application services implement workflows; infrastructure handles providers, persistence, tools and operating-system effects; bootstrap creates and connects collaborators. This separation must hold even when adding a feature that initially appears to affect only one frontend.

| Layer | Directory | Responsibility | Must not own |
|---|---|---|---|
| Domain contracts | `core/models`, `core/ports` | Shared typed values, events, API-independent ports | Network clients, filesystems, UI, runtime initialization |
| Application | `application` | Agent turns, conversation flow, scheduling, context, sessions, workflows | Concrete provider HTTP calls, terminal presentation |
| Infrastructure | `infrastructure` | Provider adapters, tool implementations, repositories, hooks, integrations, external I/O | UI command dispatch, independent frontend workflows |
| Frontends | `interfaces/cli`, `interfaces/telegram`, `interfaces/headless` | Inputs, menus, event projection, user interaction | Dependency construction, provider/client internals |
| Shared UI | `interfaces/shared` | Presentation-safe formatting and localization | Application rules or network integrations |
| Composition | `bootstrap` | Dependency creation, lifecycle and ownership | Domain policies or UI rendering logic |
| Resources | `resources` | Static prompts, languages, bundled skills and agent presets | Runtime I/O and mutable application services |
| Entrypoints | `cli.py`, `runtime.py`, `__main__.py` | Select a frontend and enter the composed process | Business logic |

### 2.2 Dependency rules

The following import matrix describes the intended layer boundaries, with mandatory contribution rules in `AGENTS.md`. The old static source-graph test is no longer part of the test suite. Behavioral architecture tests instead exercise runtime composition and isolation. In particular, infrastructure may import application, but application may not import infrastructure; UI interfaces may import application and core, but not concrete infrastructure or bootstrap modules.

| Importing owner | Allowed target owners |
|---|---|
| `CORE` | `CORE` |
| `APPLICATION` | `CORE`, `APPLICATION` |
| `INFRASTRUCTURE` | `CORE`, `APPLICATION`, `INFRASTRUCTURE`, `LIBRARY` |
| `INTERFACE_CLI` | `CORE`, `APPLICATION`, `INTERFACE_CLI`, `INTERFACE_SHARED`, `RESOURCE` |
| `INTERFACE_TELEGRAM` | `CORE`, `APPLICATION`, `INTERFACE_TELEGRAM`, `INTERFACE_SHARED`, `RESOURCE` |
| `INTERFACE_HEADLESS` | `CORE`, `APPLICATION`, `INTERFACE_HEADLESS`, `INTERFACE_SHARED`, `RESOURCE` |
| `INTERFACE_SHARED` | `CORE`, `APPLICATION`, `INTERFACE_SHARED`, `RESOURCE` |
| `RESOURCE` | `RESOURCE` |
| `LIBRARY` | `LIBRARY` |
| `COMPOSITION` | All defined owners |
| `ENTRYPOINT` | `ENTRYPOINT`, `COMPOSITION`, `CORE` |

The import matrix is a code-review policy, not a description of every existing import. For example, `interfaces/cli/ui/prompt.py` imports a concrete clipboard adapter. This dependency does not expand the allowed imports. Review new module dependencies against the matrix and test affected runtime composition and isolation

The main contracts are `core/ports/*`, implemented by adapters in infrastructure or composition. Typical examples are model invocation, tool catalog/execution, event delivery, settings and storage, permission decisions, interactions, workspace provisioning, cancellation, and diagnostics. Data crossing boundaries should use `core/models/*` rather than transport-specific HTTP messages or terminal widget objects.

### 2.3 Runtime composition and lifecycle

1. `necli.cli` exposes `cli`, `run`, `serve` and `tg` as Click commands. It initializes process prerequisites for every command except `run`, and supports lightweight `--help` without assembling the complete runtime
2. `run` validates arguments and reads standard input once before composing the runtime in the same process. `cli`, `serve`, and `tg` delegate to `python -m necli.runtime` through POSIX process replacement or a supervised Windows subprocess
3. `bootstrap/*` constructs settings, provider/plugin registries, model access, tool registrations, repositories, event sinks, agent runs, and frontend-specific services
4. Each agent run owns its conversation-facing state, tool result cache, recording/projection, and cancellation-sensitive work. The containing lifecycle closes active resources when execution ends
5. The frontend receives application events and converts them into terminal, Telegram, or headless output

`bootstrap/headless_root.py` owns shared runtime composition used by terminal, Telegram and headless execution. `bootstrap/terminal_entry.py` supplies deferred invocation adapters. For `cli`, `serve`, and `tg`, the entry point hands off to `runtime.py`, which routes the command back through Click with its production invocation. These commands run process initialization before the handoff and again on re-entry through Click. Headless `run` instead composes in the current process after validation

`bootstrap/terminal_root.py` adds terminal services and callbacks. `bootstrap/terminal_shell.py` binds UI dependencies into the shell factory. `bootstrap/terminal_launcher.py` resolves startup and resume history and closes the lifecycle if startup is rejected or fails before handoff. Once `run_terminal` takes over, it owns shutdown. PDF, Excel and SVG backends load when their formats are actually used. The MCP SDK loads on server connection, and web backends load when the corresponding tools are called

`bootstrap/container.py`, `bootstrap/tool_registry.py`, `bootstrap/providers.py`, and the frontend factories are the starting points when tracing dependency ownership. `bootstrap/model_routes.py`, `bootstrap/model_invocation.py`, and `bootstrap/workspace.py` bind constructors for routes, model sessions and helpers, and Git worktrees. Frontend and subagent composition each construct their own preset service and filesystem repository. Frontend composition uses `bootstrap/presets.py`; subagent composition constructs the pair directly. Do not instantiate HTTP providers, persistent repositories, or tool registries inside a domain workflow to avoid passing an existing dependency.

### 2.4 Adding and changing components

- **New model provider:** implement a provider adapter and register a `ProviderPlugin` through provider composition. Keep wire protocol, authentication and discovery in infrastructure; expose normalized application-facing model responses
- **New tool:** define its descriptor, policy, schema and handler in `infrastructure/tools`; add it to `bootstrap/tool_registry.py` so every frontend and model sees the same catalog
- **New frontend:** translate inputs into application requests, consume typed events, and let bootstrap wire dependencies. Do not copy the agent loop
- **New persistent feature:** define the application behavior and a suitable port, implement storage in infrastructure, and compose the implementation at startup
- **Change to subagents:** preserve run-scoped isolation, one task dependency graph, tool policy and actual workspace semantics. Do not introduce a second independent agent loop

## 3. Installation, launch, and entry points

### 3.1 Requirements

Run `python install.py` with Python 3.10+ from a complete checkout on Linux, macOS, or Windows. The installer reuses an existing uv or downloads the official installer, prepares `.venv`, and runs `uv sync --locked --inexact` to install the locked application dependencies without removing extra packages from an existing environment

The installer publishes `necli` in uv's user executable directory and adds that directory to PATH if necessary. Open a new terminal after a PATH update. If the shell does not support automatic setup, the installer prints the executable path and the directory to add manually. The command points to the checkout's environment and does not change the caller's working directory. Keep the checkout in place and rerun the installer after updating the lockfile or moving to another checkout

For development or manual installation from the checkout:

```bash
uv sync
uv sync --extra dev
uv run necli cli
```

Alternative full-checkout entrypoint:

```bash
uv run python -m necli cli
```

The standalone `necli` without a command is not the documented guaranteed Click path; explicitly choose `cli`, `run`, or `serve`

### 3.2 Interactive mode

```bash
uv run necli cli [--api PROVIDER] [--model MODEL] [--workdir PATH] [--resume SESSION]
```

| Option | Meaning |
|---|---|
| `--api`, `-A` | Select a configured provider and save the active provider and model during terminal startup |
| `--model`, `-m` | Select model ID or display name |
| `--workdir`, `-w` | Agent's working directory, default current directory |
| `--resume`, `-r` | Resume a stored session |

First run requires confirming the language and theme. In the interactive shell, `/api` manages providers, credentials, and ChatGPT sign-in, `/models` chooses models and routers, and standalone commands manage preferences: `/helpers`, `/params`, `/prompts`, `/mcp`, `/lsp`, `/ui`, `/statusline`, `/lang`, and `/insights`. Working-directory selection affects relative tool paths and local environment for executed shell commands.

### 3.3 Headless mode

```bash
uv run necli run 'Review this patch' --workdir /path/to/repo --json
printf 'Summarize these files' | uv run necli run --quiet
```

`run` accepts prompt words as positional arguments and optional piped stdin, separated with a `--- STDIN ---` section when both are supplied. It creates a one-shot agent invocation without opening the interactive terminal shell. Application streams use UTF-8, including redirected output. With an explicit prompt, idle inherited stdin is not read. On Windows a supervisor waits for the runtime and returns its exit status without relying on process-overlay semantics or inherited CRT descriptor numbers

| Option | Meaning |
|---|---|
| `--api`, `-A` | Configured provider |
| `--model`, `-m` | Model for this run |
| `--mode` | `agent` (default) for single-worker delegation or `swarm` for Python workflows |
| `--workdir`, `-w` | Working directory |
| `--base-url` | Ephemeral OpenAI-compatible endpoint; requires `--model` |
| `--key` | Ephemeral key override; otherwise `NECLI_API_KEY` can supply it |
| `--json` | JSON summary to stdout |
| `--full-json` | Complete response/tool event report in JSON |
| `--quiet`, `-q` | Suppress normal successful output |
| `--timeout` | Overall run timeout in seconds |
| `--allow-all` | Grant all tools for the process; use only in trusted automation |

`--api` and `--base-url` are mutually exclusive; so are `--json` and `--full-json`. When `--full-json` is used, the output has fields for success, model, working directory, statistics, final text, model responses and tool calls. The command reports errors through Click/JSON error handling and returns a non-zero exit status on failure. Interactive input requests are not suitable for unattended headless runs.

Ordinary runs retain usage counters without archiving completed response and tool payloads in the headless projection. `--full-json` intentionally retains those payloads until the report is emitted, so its memory use grows with report size. HTTP JSON mode retains counters only, and SSE releases each report after delivery

In `run` and `serve`, the headless loop keeps the system instructions assembled for the turn on each model request, including tool results, output continuations and finish reminders

Raw API response logging defaults to off for `run` and `serve`, preventing retention of all SSE events solely for diagnostic reconstruction. Set `NECLI_LOG_API_RAW=1` to enable it or `NECLI_LOG_API_RAW=0` to disable it explicitly in any mode. Interactive execution keeps raw API logging enabled by default. Other diagnostics remain enabled

`--max_tokens` limits each model response, not the total token usage of a run. A zero value uses the provider default. When the provider reports `length`, `max_tokens`, or `max_output_tokens`, the headless loop requests continuation up to three times consecutively. Tool calls reset this counter. Responses from incomplete streams do not trigger this continuation policy. The existing truncated-text retry policy remains unchanged. Every successful headless response requires an explicit `finish`, even when no other tools were used. Plain text triggers up to three reminders to call `finish`. If the model still returns text without `finish`, the run fails instead of accepting it as successful output. Tool calls reset the reminder counter

### 3.4 HTTP server

```bash
uv run necli serve --host 127.0.0.1 --port 8080 --workdir /path/to/project
uv run necli serve --host 0.0.0.0 --token "$NECLI_SERVE_TOKEN"
uv run necli serve --base-url http://127.0.0.1:9000/v1 --model local-model --key local-key
```

`interfaces/headless/server.py` exposes the existing application engine through the standard-library threaded HTTP server. Bootstrap supplies a fresh headless invocation for every request, isolating conversations, provider overrides, permissions, tool registries, background state, and event loops. Requests share the selected filesystem directory and persisted configuration, not conversation state. The server does not offer session continuation or an OpenAI-compatible chat endpoint. Startup does not consume stdin, and `serve --help` does not construct runtime dependencies

| Option | Meaning |
|---|---|
| `--host` | Listening IPv4 address or hostname, default `127.0.0.1` |
| `--port` | Listening port, default `8080`, or `0` to select a free port |
| `--token` | Bearer credential for `/run`, also read from `NECLI_SERVE_TOKEN` |
| `--api`, `-A` | Configured provider, mutually exclusive with `--base-url` |
| `--base-url`, `--model`, `--key` | Transient provider and model selection, with `NECLI_API_KEY` as key fallback |
| `--effort`, `--max_tokens` | Per-request generation settings without persisting overrides |
| `--workdir`, `-w` | Existing directory used by every request, default current directory |
| `--timeout` | Positive per-run execution deadline in seconds, default `300` |
| `--allow-all` | Allow tools without interactive confirmation |

`GET /health` returns `200 {"ok":true}` without authentication. `POST /run` accepts `Content-Type: application/json`, an explicit `Content-Length`, and a JSON object with a nonempty string `prompt` and optional boolean `stream`. Other fields, chunked request bodies, and bodies larger than 1048576 bytes are rejected. When a token is configured, `/run` requires `Authorization: Bearer TOKEN`. A token is mandatory for bind hosts other than `127.0.0.1` and `localhost`. There is no browser CORS or TLS layer

```bash
curl http://127.0.0.1:8080/run \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Review this project"}'
```

The JSON response has `ok`, `text`, `model`, `workdir`, and `stats`. Statistics include `duration_sec`, `model_calls`, `tool_calls`, `input_tokens` excluding cache reads, `cache_read_tokens`, and `output_tokens`. Invalid requests or `ValueError` during model preparation return `400`, missing or invalid credentials return `401`, oversized bodies return `413`, unsupported content types return `415`, missing body lengths return `411`, other preparation or runtime failures return `500`, and execution timeouts return `504`. Unknown routes return `404`. Error responses have `ok: false` and `error`

With `"stream":true`, the response uses `text/event-stream` and flushes named UTF-8 SSE events. `chunk` contains incremental text as `{"text":"..."}`. `response` contains a completed model response and token counters. `tool` contains tool name, arguments, status, exit code, output, and command. `result` contains the same final report as JSON mode. Failures after streaming starts emit `error` rather than changing the already-sent HTTP status. Streams end by closing the connection. Every execution closes its agent run on completion, failure, or cancellation. Ctrl+C cancels active executions and joins request threads before the listener exits. As in headless mode, interactive polls and confirmation dialogs are unavailable

## 4. Runtime data, configuration, and paths

### 4.1 Data root

The resolved state directory is selected in `infrastructure/persistence/settings_store.py` and reused by `infrastructure/configuration/paths.py`:

1. `NECLI_HOME`, when set, is used first
2. A source checkout is recognized when a `pyproject.toml` and `src/necli` are present at the expected root; it uses that checkout's `.data/`
3. Other source or installed layouts fall back to `~/.necli`

If source files are copied outside a complete checkout, they no longer qualify for checkout-local `.data/`. Set `NECLI_HOME` for a predictable isolated workspace.

### 4.2 Files and directories

Runtime files and directories are created under `NECLI_HOME` or the resolved data root:

| Path | Contents |
|---|---|
| `config.json` | General settings |
| `apis.json` | Provider definitions, API keys and model routers |
| `chatgpt_auth.json` | Browser OAuth credentials grouped by provider ID |
| `ui.toml` | Inherited terminal appearance and local presentation overrides |
| `hooks.json` | Hook definitions |
| `mcp_servers.json` | MCP servers |
| `lsp_servers.json` | LSP servers |
| `pinned_sessions.json` | Sessions protected from cleanup |
| `history` | Interactive input history |
| `agents/<name>/AGENT.md` | User-editable subagent presets |
| `prompts/<name>.md` | Named user-role instructions |
| `skills/<name>/SKILL.md` | User-authored skills |
| `subagents/<run-id>/` | Subagent status and artifacts |
| `sessions/<session-id>/` | Transcript, session summary, plan and notes |
| `insights/` | Generated HTML reports |
| `clipboard_images/` | Clipboard images |
| `uploads/` | Temporary uploads |

Some paths are created only when their feature is used. Secrets in `apis.json` and `chatgpt_auth.json` must not be committed. Configuration is persisted through repositories and atomic writes; do not directly mutate a cached settings dictionary from unrelated modules.

### 4.3 General settings

The defaults reside in `infrastructure/persistence/settings_store.py`. Important keys include:

| Setting | What it controls |
|---|---|
| `active_api`, `active_api_model` | Current model selection |
| `temperature`, `max_tokens`, `reasoning_effort`, `pro`, `fast`, `thinking` | Generation parameters. Pro mode adds `reasoning.mode: "pro"`. Fast mode adds `service_tier: "priority"`. Both default to off and are independent of each other and reasoning effort. Intended only for GPT models, with no model validation |
| `stream_idle_timeout` | Maximum idle period waiting for a provider stream chunk; default 180 seconds |
| `helper_provider`, `helper_model` | Optional helper route |
| `image_provider`, `image_model`, `image_model_mode` | Image description route and fallback/all-images behavior |
| `helper_compress`, `helper_autoprune`, etc. | Which auxiliary actions use the helper model |
| `mentor_enabled`, `mentor_provider`, `mentor_model`, `mentor_max_rounds` | Optional review/repair workflow |
| `disabled_tools` | User-disabled tool names. Always-enabled tools ignore this setting |
| `user_prompt_enabled`, `active_user_prompt` | Selected custom role instructions |
| `telegram_*` | Telegram bot, chat and delivery behavior |
| `proxy` | Global HTTP/SOCKS proxy fallback |
| `autoprune_*` | Context-management switches and thresholds |
| `background_autoresume` | Resume on completed background work |
| `notifications_enabled`, `update_check_enabled` | Desktop notifications and update checks |

Nested terminal menus retain the selected row when returning from a submenu or editor, independently at each level. The cursor starts fresh when the command is reopened

Selected catalog and model rows retain the text colors of labels, descriptions, metadata and status values, matching compact settings menus

The application separates persistence (`SettingsPort`, adapter/repository) from the menus used to edit settings. The `ui.toml` customization resolves a single `extend` chain and applies section-based appearance overrides without altering model/tool contracts. Packaged TOML resources own presentation defaults and built-in palettes. Each invocation caches validated appearance without checking files during rendering. User submissions and slash commands check the participating documents for external edits, while background resumptions retain the cache. UI settings writes invalidate it immediately. Presentation revisions advance only when appearance is rebuilt, and individual color reads do not copy the palette

At startup, each terminal, standalone Telegram service, headless run, or HTTP request captures its own active settings. These include the selected role and whether it is enabled, active model, generation parameters and timeout, helper and mentor routes, tool availability, context pruning, background resumption, language, keyboard and notification preferences, and Telegram delivery options. A terminal and its attached Telegram bridge use the same settings. Changing an active setting applies there immediately and saves a default for future invocations without changing any other running invocation. Request flags such as `--effort` override the invocation only and do not save a default. Provider/model pairs are saved together. Concurrent updates to different settings in the same file are serialized so one writer does not replace the other writer's update.

The data root still owns the prompt library, shared provider and integration definitions, credentials, permanent permissions, filesystem policy, proxy, appearance files and archives. Editing a shared definition is not the same as selecting it for an invocation. Temporary `session` and `process` permissions belong to the owning invocation, including under `serve`. Use distinct `NECLI_HOME` directories if the shared files and defaults must also differ.

### 4.4 Automatic cleanup

`infrastructure/configuration/data_cleanup.py` runs a retention pass on startup no more than once per day. It removes known obsolete root files, empty unpinned sessions, sessions older than 14 days (preserving the newest 100 and pinned sessions), subagent runs older than 14 days, and temporary clipboard/upload content older than seven days. User skills, presets and main configuration are not disposable cleanup targets. Unreadable pinned-session data causes session cleanup to be skipped rather than risking deletion.

## 5. Model providers, authentication, and routing

### 5.1 Providers and the plugin registry

Provider orchestration belongs to `application/providers/service.py`; concrete drivers are under `infrastructure/providers`. `bootstrap/providers.py` constructs `ProviderRegistry`, `ProviderPluginRegistry`, model discovery and the administration adapter. A provider plugin can supply creation, OAuth/key authentication, usage reporting, model discovery, price synchronization and provider templates.

Built-in families include OpenAI-compatible chat completions, Anthropic Messages, ChatGPT OAuth, and virtual router providers. Provider templates also expose named endpoints such as OpenAI, Anthropic, Google through its compatible endpoint, OpenRouter, Groq, xAI and Ollama. Other compatible endpoints may be configured manually.

The provider configuration uses `apis.json` collections for `providers`, `keys` and `routers`. A definition contains an ID/name, wire type and API format, base URL, model catalog and default, timeouts, authentication settings, optional headers, proxy, enabled/streaming flags, and provider-specific `extra` options. API keys may be stored as multiple named entries with request limits/balance metadata. Credential balances are bounded at zero, including when a request costs more than the remaining balance. Credential rotation and per-request refresh are implemented in the provider infrastructure rather than in the agent loop. Model requests use one shared outer retry policy with six retries after the initial request. Each retry publishes its counter and error to the terminal UI. In Telegram, including silent mode, the retry counter appears at the bottom of the task preview after a blank line. The notice disappears when the response resumes. If the task fails, even without a retry, the final preview shows the localized cause in the same place. Raw provider diagnostics stay in the service logs. A stream that never delivers a single chunk is retried at most twice before its idle timeout surfaces. Transport adapters perform one attempt, including on rate limits, and exhausted credentials rotate before the next outer attempt. Proxy failures returned as response text use this same policy rather than adding continuation messages to the conversation. SSE errors reporting `upstream stream failed` without a numeric status use the shared retry policy. Explicit numeric error statuses retain their existing classification. Streams ending without a terminal event use the same bounded retry policy, including clean transport EOF, unless an image helper is configured for the failed photo request. Permanent HTTP errors, including non-streaming helper errors, and requests with confirmed tool calls are not replayed. After a terminal stream marker or finish reason, the runtime drains trailing usage for at most one second, then closes the stream and processes the response even if the server keeps the connection open. An idle connection after a terminal marker does not trigger regeneration

In Python, the OpenAI-compatible Chat Completions and native Anthropic Messages transports open an HTTP client on the first request of each turn or subagent execution. Both the default HTTPX and optional aiohttp paths for Anthropic support reuse. Streaming and buffered requests, including helper calls using the same transport, reuse the owner's connections when the server supports keep-alive. The client closes when the owner finishes, fails, is cancelled, or, for the main agent, returns to wait for background work. A resumed turn opens a fresh client without closing clients of workers that are still running. Clients are isolated by effective proxy within each owner. Authorization and timeouts remain request-specific, and responses do not carry cookies to later calls. Calls outside a turn or subagent execution use a short-lived client

### 5.2 ChatGPT OAuth

`infrastructure/providers/chatgpt/` handles browser sign-in, token persistence, a fixed built-in model catalog, usage reporting and the Responses transport. Authentication is distinct from adding an API-key provider. OAuth credentials are stored in `chatgpt_auth.json` under an `accounts` mapping keyed by provider ID, not copied into the generic key list. Existing single-account files remain readable and are migrated when credentials are saved. Repeating the ChatGPT sign-in action in `/api` creates another independent provider labeled by email. `/models` lists each account separately for switching, with isolated tokens, model catalogs and usage caches. Deleting an account in `/api` removes its provider configuration, model catalog, saved credentials and cached usage without affecting other accounts. Deleting the active account also clears the active provider and model selection. The plugin advertises OAuth, catalog discovery and usage reporting to `/api`, `/models` and the UI.

Adding an account through `/api` opens browser sign-in directly and uses the global proxy setting for token exchange. After sign-in, set a separate HTTP or SOCKS proxy in `/api` → account → **Account proxy**. The account proxy overrides the global `/proxy` setting for model requests, OAuth token exchange and refresh, and usage requests. Browser sign-in itself still uses the browser's network settings. Submit an empty field to use the global proxy setting again

The ChatGPT OAuth catalog contains `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`, and `gpt-6.3-astra` in that order. Discovery returns this built-in list without network requests or token refresh, with the shared default context limit. Input/output prices for known models come from the built-in public API pricing catalog and serve as cost estimates, not subscription charges. OAuth access uses subscription limits. Saved OAuth models with both prices at zero use the built-in estimates without a refresh. Explicit nonzero rates are preserved until replacement refresh in `/models`. Providers normalize their wire events before returning them to the application. HTTP/SSE request lifecycle and token refresh remain inside provider adapters. Request retries belong to the shared outer provider retry layer

ChatGPT OAuth separates streamed reasoning parts with a space when the response does not already include whitespace at the boundary. Compact and expanded output use the same text without added line breaks

### 5.3 Discovery, model metadata and accounting

When adding a provider in the terminal `/api` menu, enter its API key in the masked field or leave it blank for an endpoint that does not require authentication. The terminal imports available models before returning to the provider list. If the catalog request fails, the provider remains saved and models can be refreshed or added manually

Model selection preserves cached provider transports, including when switching between a router and one of its models directly. With the same account, model and generation settings, ChatGPT requests retain their transport session identity instead of resetting cache affinity solely because the selection changed. Provider configuration changes and explicit refreshes still invalidate transports. Toggling prompt caching for the active provider reopens its conversation while preserving history, so the next request uses the updated cache policy. Model selection takes effect immediately, including during an active turn. An unfinished model response stops. If it did not dispatch any tools, the same request restarts with the selected model. Tools that already started finish normally, and the next request sends their results to the selected model. Explicit conversation refreshes wait for the active turn to finish or pause before replacing its conversation. The selection is saved only after activation succeeds. Server-side cache hits depend on matching prompt prefixes and provider cache availability

The terminal `/models` menu opens a dedicated alternate screen using the same lifecycle as `/git` and fills the available terminal height. Width is calculated from the longest model name, a five-space gap, metadata columns and indicators, capped by terminal width. Each provider appears once as a group heading with subscription usage in brackets or monetary balance. Its models occupy individual rows below the heading without repeating the provider name, indented two additional spaces relative to provider headings. Input/output prices and context size appear in aligned Input, Output and Context columns to the right, with one header row at the top, followed by the active-selection marker. Prices contain at least four digits in total without leading padding zeros, using three decimal places for single-digit integer parts and two for larger integer parts, such as `2.000$` and `25.00$`. Larger values are not truncated. Narrow terminals hide metadata before truncating model labels. One blank row separates search from the list, which extends to the bottom of the frame without a separate details block. Ctrl+P pins or unpins a model. Pins persist across sessions and are scoped by provider and model ID. Pinned models appear both in a separate Pinned group before the provider groups and under their original providers, retaining their provider-scoped identities. In the Pinned group, the provider ID follows the model label in parentheses and is included in the menu width calculation. Both entries select the same model, and Ctrl+P on either entry removes the pin without removing the provider entry. When a row is removed from the Pinned group, the cursor stays at that position and highlights the next visible model. Unpinning from a provider group keeps that model highlighted. Search remains available without filter tabs. Refresh and router actions remain at the bottom, separated from model entries by a blank row. Other model selectors retain their existing presentation

The `/tools` and `/sessions` lists and the first screen of `/permissions` use the same dedicated terminal-screen lifecycle, rounded frame, search field and full-height scrolling as `/models`. A blank row separates search from list content. The session catalog fills the terminal width. The `/api` provider list uses the same full-height searchable catalog as `/tools`, with ChatGPT sign-in and provider creation grouped below a separator at the bottom. The synthetic `routers` provider is excluded from `/api`, while routers remain available and managed through `/models`. Its credential, model-management, and format-selection menus use the shared compact settings frame. Provider rows show separate Base URL, Keys, Models, and Balance columns and mark the active provider. OAuth subscription limits occupy the balance column. Account settings open immediately using cached usage, without a blocking forced refresh after the catalog closes. Search matches names and URLs, live limits preserve search and selection, and separate sign-in and add-provider actions remain available when the list is empty. The tool catalog sizes its columns to fit descriptions when terminal width permits. The permission list includes extra horizontal room. Enter toggles the selected tool directly. Nested permission editors retain their existing presentation and behavior. Provider editors retain their configuration workflows. The session catalog groups pinned sessions and local activity dates, searches session titles with fuzzy matching, and shows cumulative tokens. Ctrl+P toggles pinning, Ctrl+A toggles other projects, Ctrl+R renames a session, and pressing Ctrl+D twice deletes it. The first press marks the row in dark red. Navigation cancels confirmation, and deleting an inactive session updates the existing catalog without reopening it

When adding a provider in `/api`, the format picker lists OpenAI first and Anthropic second. OpenAI is highlighted by default

Model catalog entries include model ID, display name, context limit and input/output price metadata. A missing context limit falls back to `core/models/constants.py:DEFAULT_CONTEXT_LIMIT`; user-configured metadata can override built-in/fallback values. `/models` and `/api` can request discovery from supported providers, while unavailable discovery does not make every arbitrary model ID invalid.

The model selection used by a run is a `ModelSelection` value (`core/models/agent.py`) rather than a mutable global provider object. Usage records should prefer provider-reported token counts; token estimation is a fallback. Prices are metadata, not a guarantee that a particular provider will report accurate billing.

### 5.4 Model routers

A router is a virtual model backed by an ordered list of one or more provider/model routes. If a provider or model is removed, its entry can be removed from the router without adding a replacement as long as another route remains. `infrastructure/providers/router.py` and `router_provider.py` implement fallback behavior. Router settings can select:

- **Sequential:** start with the first configured route, then start each subsequent request with the last route that returned a response or began streaming. On an early failure or first-response timeout, try the next route in order and wrap around at the end. Set **Model rounds** in the router details in the terminal or Telegram to choose the maximum number of passes per request. The default is one pass. Set **Pause between rounds** to choose how many seconds to wait after a fully failed pass, only if another pass remains. The default is 2 seconds. Fractional values are supported, and 0 skips the pause. Stop on the first successful route. If all passes fail, return an error and keep the previous starting route. The starting route is kept in memory for the lifetime of the cached router instance
- **Parallel:** start candidates together, keep the first viable result and cancel the others
- **Automatic:** once at the start of each user turn, ask the configured helper or an explicitly selected non-composite decision model to choose a candidate by task complexity. Arrange candidates strongest to weakest using the ordering controls in terminal or Telegram menus. This order is the user-defined capability ranking, not an inferred price ranking. Optional per-router guidance describes model specializations

Automatic classification uses a bounded text-only conversation excerpt without tools and returns a candidate number. Decision errors, invalid choices, or unavailable helper settings select the strongest candidate and log the failure. The selected route is pinned before the executor request and remains unchanged on errors, request retries, tool continuations, background resumptions and automated mentor feedback. Only the next user message resets the selection. Executor failures use the shared retry policy without switching candidates or repeating classification. Sequential and parallel modes retain their own fallback behavior. The response timer also bounds classification when configured. Classification usage is billed separately to its decision provider and is not included in the executor response usage. The persisted `mode` replaces the old `parallel` flag, which remains readable for existing configurations. Editing routes, names, or response timing preserves decision-model and guidance settings

Routers are managed under `/models` and persisted in `apis.json`. Terminal router selection levels use compact framed menus. The terminal router details show subscription usage and reset countdowns alongside authenticated subscription routes. The terminal input header shows remaining subscription percentages and reset countdowns only for the authenticated account that last served the selected router in the current chat. It updates when a different account wins and otherwise shows the router's monetary balance if no authenticated subscription account has been selected. The terminal input header shows the selected router name directly, without a `routers` provider prefix. After streaming has begun, a different candidate must not be spliced into the already-visible response. The actual winning child provider is needed for usage and balance accounting

### 5.5 Helper, image, and task model choices

`application/model_routes.py:ModelRouteResolver` derives the effective route from settings and the current main model. Named actions such as compression, autoprune, recap, `/poke`, reflection and insights can choose main or helper independently. Missing/unavailable helper configuration falls back to the main model.

For subagents, an explicit task or preset model takes precedence. `scout`, `implement` and `verify` default to the helper route, while automatic `merge` uses the main model. Tasks always specify `model` and `provider`: use `"default"` for both to select the role profile and default route, or provide both concrete IDs. Missing fields are filled with `"default"` by the shared validator. Default and concrete IDs cannot be mixed. `main` and `help` are not valid task model choices. The image route supports fallback behavior or a mode that describes images before the main request. In fallback mode, new and historical photos remain images after successful requests and session reloads. When an image route is configured, the first failed request containing photos reaches the image helper without transport retries, including incomplete streams and unconfirmed tool-call fragments. Confirmed tool calls are not replayed. The helper replaces each affected photo message with its description, which is retained with the attachment for subsequent history replay. Descriptions are synchronized and saved after user turns, background resumptions and mentor continuations, including failure or cancellation after successful description. Text-only retries retain the normal retry policy. Without an image route, photos remain intact and ordinary provider retries apply. The all-images mode still describes new photos before the main request. If image description fails, the surfaced error identifies the selected image provider and model and retains the original main-model error as its cause. Permanent helper HTTP errors stop after one attempt. An unavailable image model must be changed through `/helpers`; the runtime does not silently substitute another model. An image-model choice does not itself imply every model/API supports vision

### 5.6 SubQ decisions

Set a SubQ API key in the terminal under **`/helpers` → Decisions (SubQ)**. The editor masks the key, stores it in `NECLI_HOME/config.json`, and shows only whether it is set. Enter `off` to remove it. Cancelling or submitting an empty value leaves the key unchanged. Saving a key does not contact SubQ or enable any automatic decisions

The shared runtime exposes `runtime.decisions` (available from an agent run as `run.runtime.decisions`) through the `DecisionService` port. Runtime components can inject that port directly. Use `await decisions.decide(state=..., questions=...)` with a text, object, or array state and a mapping of question names to `YesNoQuestion`, `ChoiceQuestion`, or `ScoreQuestion` from `core.models.decisions`. Pass `images=` only when the decision needs them. The result contains typed answers by name, the model identifier and input-token usage. Callers set thresholds and handle failures themselves. `is_configured()` checks key presence locally, and requests raise `DecisionNotConfigured` for a missing key or `DecisionError` for a failed request, with the HTTP status when available

The adapter uses SubQ Snap 1.3 and the global proxy when configured. It reads the current key and proxy for each call, sends only the state, questions and images supplied by the caller, and makes no automatic retries or fallback requests

## 6. Agent execution, streaming, and events

### 6.1 Shared model/tool loop

The central execution abstraction is `application/agent/loop_kernel.py:ModelToolLoop`. It is shared between main-agent and subagent work. The loop is driven by four contracts:

| Contract | Function |
|---|---|
| `ModelRequestPort` | Produce one normalized assistant response from current messages and tool schemas |
| `ToolExecutionPort` | Execute selected tool calls and return their results |
| `ConversationPort` | Record assistant/tool messages in valid provider order |
| `LoopPolicy` | Determine continuation, termination, and policy-driven stops |

`RunProfile` bundles these collaborators; `RunBudget` supplies an optional iteration ceiling; `ToolCatalogView` provides the effective registered schemas. On each iteration the loop checks stop policy, requests a response, appends it, extracts native tool calls, executes them as required, appends results, and decides whether to continue. It does not contain Telegram or terminal widgets.

`application/agent/engine.py:AgentEngine` prepares and finalizes a turn around that loop. `AgentRun` (`application/agent/runner.py`) owns the execution context, events and close operation. Main-agent policy and streaming support live in adjacent `application/agent` modules. An absent `max_iterations` represents an unbounded main run. Main agents can complete ordinary conversation with one text message before any tool call in the current turn. After a main-agent tool call, completion requires a successful `finish` tool call. Its optional string `text` supplies a new final user-visible answer. Without text, completion retains the latest nonempty assistant answer without displaying or saving it again. Completion text is rendered as an ordinary assistant answer before the work summary. The control call is not displayed as a tool or counted as a work-tool invocation. Plain assistant text after a tool call receives a reminder to continue the task or call `finish` without repeating an answer that is already shown. Stop hooks still apply to main-agent completion, including the retained answer when `finish` has no text. Subagents have no `finish` tool and complete with a final answer. Workers with the default role report can receive formatting reminders without a retry limit. The Swarm verifier's default report is assessed independently of execution status. Swarm tasks with a response schema return validated JSON and have a bounded number of format corrections. Merge has no required report format. Their prompts never inherit the main agent's role, base instructions, custom user prompt, project instructions, or proof text. Runtime environment metadata is acquired separately. Model and provider identifiers are not injected into system prompts for main agents or workers. Existing worker instruction blocks live in `resources/prompts/subagents.py` and are assembled with bundled role instructions by `bootstrap/prompts.py`. Only implement receives independent copies of the batching, outcome discipline, and verification blocks. Cancellation, failures and resource budgets remain independent stop conditions

Subagent requests within a dependency wave order identical instruction and environment blocks by how many workers share them. This places shared role instructions, briefs, and dependency context before worker-specific worktree paths and acceptance criteria when they are shared by more workers, so compatible requests can reuse a longer provider prompt-cache prefix

### 6.2 Request and response normalization

Providers translate protocol-specific responses into `core/models/provider_messages.py` and canonical streaming events in `core/models/streaming.py`. The shared `request_stream` consumes events and returns either a complete assistant message or an explicit stopped/failed/incomplete outcome. It closes the stream iterator on every exit path.

Native function calling is the supported tool protocol. Schemas presented to a model are derived from canonical tool descriptors, filtered by mode/user availability and then adapted to provider-specific strictness. The built-in catalog exposes a compact projection that keeps argument shapes, names, descriptions, enumerations, and declared defaults. Local validation retains bounds, lengths, patterns, and cross-field conditions omitted from that projection. This projection does not rewrite external MCP schemas. `infrastructure/providers/tool_schemas.py` handles compatible strict schema conversion. External MCP functions are not forced into strict decoding, so a server can use constraints outside the provider's strict schema subset. For Claude Opus, Sonnet, Haiku, Fable and Mythos model IDs, tool schemas retain optional parameters without strict decoding to avoid strict schema complexity limits. Unsupported numeric, string-length and array constraints and root-level `oneOf`, `allOf` and `anyOf` conditions are removed from transmitted tool schemas regardless of provider, while local validation retains the original constraints. Router routes apply this adjustment to each selected model independently. The `finish` schema explicitly uses `strict: false` so its `text` argument remains optional and an empty argument object `{}` can confirm an answer already given in the previous response. Tool outputs return as structured tool-result messages associated with the originating call IDs, not as instructions disguised as a user message.

### 6.3 Live streaming and tool calls

Completed inline `read` and `grep` calls in the main transcript appear immediately in an updating compact scan block across execution batches. The block is finalized before another tool, assistant text, or stream completion. A single scan remains a normal tool entry in the transcript. Subagent execution logs show each call separately without scan grouping. Each `read` shows its file and inclusive line range, updated from the actual result on completion. Each `grep` shows `pattern -> path`, with include globs in place of the pattern for file listings. Long details wrap instead of being truncated. These details persist in archived task logs

Anthropic request conversion omits empty text blocks and messages that have neither content nor tool calls. Empty tool results retain their call IDs and empty content. Anthropic response parsing preserves exposed `thinking` text in ordinary responses and in both HTTP streaming transports. Empty thinking blocks and signatures do not provide displayable reasoning. Reasoning is committed to scrollback before native tool output and is not repeated in live tool previews. Each new model response starts with fresh reasoning presentation and its own replay item, even when iteration numbers repeat across user turns. Explicit completion-preview reset events retain reasoning only within the current response. Live reasoning and tool previews are separated by a blank row. Reasoning starts with `symbols.thinking_emoji` followed by a space instead of the tool-summary marker, with no heading or duration label. Compact mode shows one styled preview row with an expand hint when clipped, and expanded mode shows the full text. Both modes start the thinking symbol at the left edge, with the full-text gutter aligned to the compact prefix by default. Streaming, saved-history replay and theme previews use the same left alignment

`application/agent/native_tool_stream.py`, `stream.py`, `stream_execution.py`, and related modules handle incremental assembly, live tool previews, inline execution of eligible sealed native calls, and deferred calls. Each `ToolPolicy` declares whether execution is inline or `after_stream` and whether scheduling is serial or parallel-safe. State-changing operations such as planning and subagent orchestration are deferred when their policy requires it.

In the interactive terminal, the `finish` call's leading `text` string is decoded incrementally, including split JSON escapes and Unicode surrogate pairs, and displayed through the normal Markdown block streamer. Ordinary assistant text and completion previews both display the active Markdown block immediately. Markdown is rendered in full before the combined dynamic area is clipped to the rows left by input, status, queued work and any active completion menu. Overflow shows the newest rendered rows and a hidden-row count, without changing the saved response. Completed blocks are printed in full to terminal scrollback. Live redraws coalesce at roughly 30 frames per second, independently of token arrival. The unfinished Markdown block reuses its rendered ANSI output and refreshes changed text no more often than every 150 ms. Width and appearance changes refresh it immediately, and completed blocks bypass this delay. Queued scrollback writes and the replacement live area share one synchronized-output transaction (DEC mode 2026) on VT terminals, so supporting terminal emulators do not display the intermediate erased frame. Preview text stays separate from model message content, and confirming the same answer does not print or replay it twice. Visible previews remain provisional until schema validation and stop hooks complete. Interrupted previews remain visible without completing the turn. The provider retry layer forwards tool argument fragments immediately and resets preview assembly when another attempt begins. In the interactive agent, inline tools execute when their individual call is confirmed by a provider completion event or by transition to a later call index. A closed JSON object alone does not authorize execution. Once a call is released for execution, an interrupted request is never replayed automatically. Only confirmed calls are retained, together with interruption metadata, so the next request can continue with their actual results

The terminal block streamer consumes newly completed lines and reevaluates the unfinished line and pending list boundary. If display cleanup rewrites the accumulated text, the streamer parses the cleaned text from the beginning. This is incremental block segmentation, not incremental Rich Markdown rendering. Live reasoning and tool previews reuse prepared content across frames at the same text, width, expansion mode, and appearance revision. Without a reliable appearance revision, styled content is rebuilt. Tool argument strings are decoded independently of spinner ticks, resuming at the last decoded position when the active call's arguments grow

Invalid or incomplete JSON arguments must not execute. The tool runtime validates normalized arguments before calling a handler; the model can receive a structured error rather than allowing a malformed request to reach the operating system.

### 6.4 Events, projections, and cancellation

Typed event models live under `core/models/agent_events.py` and `core/models/events.py`. Event sinks form the boundary between workflows and presentation. The terminal presenter (`interfaces/cli/ui/agent`), Telegram mirror and headless projection interpret the same execution events differently. Typed session/event recording preserves the information needed for replay and reports. Stream updates contain cumulative snapshots that replace the current text rather than append to it. Provider text and reasoning are buffered between rate-limited snapshots, with pending content flushed before tool delivery and stream completion or failure. Session recording and headless projections do not archive transient events. Telegram keeps bounded recent presentation history while preserving complete final answers. Full tool results remain available in session activity and task inspection. The run-owned result expansion cache keeps its LRU entries in temporary files rather than retaining full outputs in RAM, and explicitly removes its storage when its run or owning conversation closes, including failure paths. Borrowed run caches survive model switches. Pruning releases superseded output from active message content and execution metadata without mutating the original execution records. Subagent pruning replaces the retained history as well as the outgoing request, and token measurement caches have bounded entry counts

Cancellation can arrive from the terminal, a frontend command, a running tool or an individual subagent. In the terminal, the first Ctrl+C requests a soft stop and the second cancels the active task and its tool scope. The terminal waits for cancellation cleanup without an automatic exit deadline, then saves the session before accepting the next turn. Further Ctrl+C presses during cancellation cleanup are ignored and never force process exit. Run-scoped cancellation and the supervisor avoid treating interruption as a new user instruction. Completed background tool results can resume work through a notification delivery path, controlled by `background_autoresume`. When a task row has focus, Ctrl+X cancels the selected task or subagent without changing the input or clipboard. In task detail overlays, Ctrl+X immediately cancels the displayed subagent task even during tool execution or force-stops the displayed background command's process group without a termination grace period. Cancellation updates its displayed status without starting a model request for the cancelled work. If nothing else remains to run or deliver, cancellation ends the wait and releases the queue. Interruption markers identifying cancelled background commands and subagent workers are prepended to the next user-initiated model message, consumed once, and discarded when switching conversations. Automatic background resumptions and mentor feedback do not consume them. A delegated run with a cancelled task does not publish an automatic continuation result

OpenAI-compatible and ChatGPT stream owners explicitly close nested provider iterators before releasing the HTTP response or interrupted WebSocket connection. The shared retry layer closes each attempt on completion, failure and cancellation, including interruption while a text callback is awaiting consumption. Closing conversation adapters accept cancellation-time text flushes without waiting for acknowledgement from consumers that have already stopped reading

### 6.5 Working view and background jobs

A background job leaves the terminal's active task list when the process exits, even if saving its result to the session fails. The displayed exit status and elapsed time describe the process, not the session save

Referenced `@` files are included in the model request with a short label telling the model to use the supplied contents instead of reading them again. Truncated files are labeled as partial. Use `@path` for files or directories, including Unicode names and absolute or home-relative paths that resolve inside the working directory. Quote paths containing spaces, for example `@"my notes.txt"` or `@'my notes.txt'`. Completion inserts quotes for names containing spaces. `@all` attaches the project, while names such as `@all_notes.txt` refer to the named file. References outside the working directory are not attached

Tool-heading input token estimates use the model-visible result after context truncation, not the complete tool output or the compact terminal preview. The prepared result is reused for the model request and retained for replay, including worker tool results

Compact tool result bodies are limited to 1,000 visible characters in addition to existing per-tool line limits. The first reached limit wins. The shared rendering budget excludes ANSI styling, terminal line breaks and the final localized hidden-line count, and includes visible gutters and line numbers. Configure it with `limits.compact_preview_chars` in `ui.toml`. This applies to plain output and structured previews such as created files and patches. Tool headings, saved results and model-visible data are unchanged. Expanded blocks bypass the budget. Both limits use the same localized hidden-line hint. When the character budget clips a preview, the count combines the remaining wrapped preview rows, including a partially hidden row, with lines already omitted by the per-tool limit

Ctrl+O toggles compact and expanded output during streaming without resetting live state. Replay defaults to 100,000 rendered characters in compact mode and 500,000 in expanded mode. Configure `limits.compact_replay_chars` and `limits.expanded_replay_chars` in `ui.toml`. The budget includes rendered line breaks but excludes ANSI escape sequences, hidden tool output, the welcome panel and the replay omission notice. Replay renders whole blocks newest first, stops at the first block that does not fit and writes the selected blocks in chronological order. The newest visible block stays whole even if it exceeds the budget. A notice identifies hidden older output blocks. Saved history and model context remain unchanged. Slash commands and their output are not retained in replay history. Their results are shown only when the command runs, while new-session resets and compression markers remain part of history management. Expanded live blocks include the complete active answer block, while reasoning follows the same expansion state as replay. In both modes, live shell calls show only the decoded command and live patch calls show only the file path. Each heading is clipped to one terminal row. Other live tools retain their raw expanded arguments. Live tool headings follow the most recently updated visible call, falling back to a remaining call when it finishes. Interleaved reasoning updates do not remove an active tool heading or reopen finalized assistant text. Live tool headings locate and decode only their display argument instead of parsing all accumulated arguments on each redraw. List previews decode at most the first three items and indicate when more items follow. Incomplete strings remain visible while streaming

Inline `<think>` blocks remain part of assistant response text in display processing, response events and session persistence, including unfinished blocks and interrupted responses. Separate provider reasoning events are unchanged

The interactive UI presents one active `Working (model) 1s` region with the current request's model, time, request/tool activity and separate input, output and cache-read token counters for the main agent and subagents. When the turn pauses for background work, both the progress region and the terminal title indicate waiting. For routed requests, the heading shows the winning route's model rather than the router name once its response starts. The selected model remains visible between tool continuations without reverting to the router name, and remains visible in waiting, stopping, stopped, interrupted and completed states, including saved-turn replay Assistant text received before native tool calls is committed to scrollback and replay history before the tool output, and resetting tool argument previews does not clear that text. A native tool with a live stream preview keeps that single animated heading with its argument in parentheses during execution, without an additional delayed tool indicator. Arguments in completed tool headings and live previews use the theme's subdued `colors.dim_text` color instead of the tool color, while file paths retain their links. The `read` and `grep` tools show neither live argument previews nor delayed execution indicators. Their completed results retain normal output and grouping. Shell result rows share one aligned gutter across the first and subsequent rows in compact and expanded views Background shell processes and subagent runs appear as independently cancellable work. Static phased subagent tool blocks list every phase as a tree beneath the existing status and token heading. Each phase shows only positive planned scout (⌕), implement (⚒), and verify (✓) counts, counting explicitly scheduled scout, implement and verify tasks. Live worker rows and phase details show scheduled tasks without automatic implementation verification chains. Each row marks running, waiting, queued or terminal state with its status glyph instead of state words, and every subagent tool-call counter uses the tools emoji instead of localized words. Verification accepts the role prompt's PASS/FAIL verdicts as well as existing checkmark reports. The phase navigation screen uses rounded frames around the phase and agent panels and the selected-agent details below them. Other subagent displays, archived task views, and background-command output views are borderless while retaining their headings, status indicators, and navigation. `infrastructure/tools/runtime/background.py:BackgroundSupervisor` owns job registration, output buffers, completion notifications, cancellation and pending result delivery.

Subagent phase details stop wrapping task descriptions and errors after their visible row budget. Phase-screen invalidation tracks row status, usage and membership plus the selected worker's detail revision, so another worker's streamed text does not rebuild an unchanged screen. Execution-log caches retain prepared prompt rows across output updates and inspect full tool arguments only in full-log mode. The overlay host reuses parsed ANSI fragments while its rendered body is unchanged and merges adjacent equal-style fragments before handing them to the terminal layout. Width, appearance, navigation and visible execution changes still refresh the output. While a subagent overlay stays open, idle timer frames refresh once per wall-clock second so every running worker's clock flips in the same frame; navigation keys, streamed output and other content changes still repaint immediately

Shell-job durations use the supervisor's monotonic clock for both running and completed jobs. Subagent-run durations use their event timestamps, so calendar and monotonic timestamps are never subtracted from one another

Running shell-job progress carries status and revision without output text. Live views request bounded output tails from the process owner. Final shell events and `tasks` inspection retain the full buffered output, including its truncation marker. The owner filters shell jobs before assembling inspection output

The background process controller waits for shell exit, pipe closure, cancellation or the next timeout deadline. It continues to supervise the process group after the shell exits if a descendant still holds an output pipe, with bounded cleanup for pipes that remain open

The `shell` tool accepts `background=true`. The agent receives an initial job reference, can continue working, and later receives the completion as a runtime notification. Output is bounded in memory and long results can be accessed through `expand_tool_result`. The agent yields for background shell work by calling `finish` with a waiting message, without cancelling pending jobs or subagents. Launching a subagent in interactive Agent mode or a workflow in interactive Swarm mode automatically suspends the main agent in `waiting` status. A pending batch containing a delegation call available in the active mode discards other tools in that batch, even if the delegation fails. Headless Swarm waits for the workflow result within the tool call. Interactive inline calls confirmed earlier in the stream execute immediately, even when delegation is available. Their results are preserved if a later call delegates work. Delegation itself waits for the complete response. No automatic model request is made while a delegated run is active. New user messages submitted during the pause can wake the main agent without stopping the delegated work or releasing the earlier queue. Progress inspection and explicit interruption remain available during delegation. Unrelated background completions cannot resume the main agent before all delegated runs finish. In the terminal and Telegram, pending background results trigger automatic resumption only while the agent is waiting, resumption is allowed by its current state, and `background_autoresume` is enabled. The terminal tool batch is recorded without an extra model request and queued notifications remain available for delivery. Background notifications are not user approvals. Tool results from a stopped turn can be kept pending for a subsequent real input rather than discarded silently.

## 7. Tool system

### 7.1 Canonical registry and policies

`bootstrap/tool_registry.py:create_builtin_tool_registry` registers canonical built-in `RegisteredTool` objects in `infrastructure/tools/runtime/catalog.py:ToolRegistry`. Each registration carries:

- `ToolDescriptor`: name, description, input JSON Schema, category, result kind and `ToolPolicy`
- An execution handler and permission assessor
- Optional mode-specific schema and availability test
- Policy flags for permitted modes/roles, scheduling, stream phase, read-only status and background capability

`infrastructure/tools/catalog.py:RegistryToolCatalog` projects descriptors for a run. It filters by enabled state, runtime availability, active mode, and filesystem restrictions. Tools requiring unrestricted filesystem access are excluded in restricted modes. The model only receives tools it is allowed to call, subject to MCP discovery described in [section 14](#14-mcp-and-lsp). Execution resolves the requested tool with the same mode and availability rules, and projects the full catalog only when an unavailable-tool error needs the available names. Availability and mode schema callbacks are queries without side effects. Dynamic MCP registrations are added through the same registry mechanism; they must not be special-cased in the agent core.

### 7.2 Built-in tools

In terminal-backed agent and swarm runs, `compress_history(text=...)` saves the agent's own continuation context without a separate model request, helper route or summary-generation retries. Its required `text` argument must be a nonblank string containing the goal, user constraints, decisions, completed changes, verification results, pending work and references needed to continue. The tool uses the shared compression persistence and timestamped display, appends the active plan programmatically and preserves the pending native tool batch so work continues without another user message. The session archive remains intact, and persistence failures retain the previous active context. The tool is unavailable in planning mode, isolated subagents and runs without a composed compression workflow. Manual `/compress` and automatic context-safety compression retain their model-assisted generation workflow

| Tool | Purpose | Implementation |
|---|---|---|
| `shell` | Run commands in the selected working directory, optionally in background | `infrastructure/tools/shell.py` |
| `read` | Inspect files including source, structured data and supported documents | `infrastructure/tools/files/read.py` |
| `grep` | Search the workspace with Python regular expressions or list files by glob. Ambiguous character sets are reported as invalid patterns | `infrastructure/tools/files/grep.py` |
| `create_file` | Create file content | `infrastructure/tools/files/create_file.py` |
| `patch_file` | Apply precise file changes | `infrastructure/tools/files/patch.py` |
| `web_search` | Search the web | `infrastructure/tools/web/web_search.py` |
| `web_fetch` | Retrieve and extract web pages | `infrastructure/tools/web/web_fetch.py` |
| `docx` | Create, inspect, edit and export Word documents to JSON | `infrastructure/tools/files/docx_tool.py` |
| `pptx` | Create, inspect, edit, render, validate and export PowerPoint presentations to JSON | `infrastructure/tools/files/pptx_tool.py` |
| `search_sessions` | Search prior saved user and assistant messages across all projects, optionally by inclusive local message dates | `infrastructure/tools/search_sessions.py` |
| `skill` | Load skill instructions | `infrastructure/tools/skill_tool.py` |
| `plan` | Maintain a structured plan | `infrastructure/tools/plan.py` |
| `compress_history` | Save agent-written continuation context from `text` without another model request and continue the same task | `infrastructure/tools/compress_history.py` |
| `subagent` | Launch one or many auxiliary agents | `infrastructure/tools/subagent.py` |
| `workflow` | Run a hosted Python workflow in Swarm mode | `infrastructure/tools/workflow.py` |
| `finish` | Complete the turn or yield while background work continues | `infrastructure/tools/finish.py` |
| `tasks` | Cancel a shell job or subagent run with `action: "cancel"` and `id`, optionally selecting a public 1-based `worker_index`. Show readable terminal job, phase, and worker rows with Ctrl+O details. Inspect active background shell jobs and session-owned subagent runs, phases, dependencies, models, timing, cancellation, usage, tool calls, output and results without waiting or consuming notifications. Output reaches the model without tool-result truncation, including complete subagent responses. Use `include_finished: true` for retained history or `id` for a specific job or run, including completed work | `infrastructure/tools/tasks.py` |
| `poll` | Ask the user for a structured choice | `infrastructure/tools/poll.py` |
| `expand_tool_result` | Read a retained result too long for the original response | `infrastructure/tools/runtime/expand_result.py` |

Terminal polls use a framed card with the current question number and total at the top. Use Up/Down to select an option and Left/Right to browse questions without submitting them. Browsing preserves the cursor, checked options, custom answers and confirmed answers. Enter confirms a single answer. For multiple selections, toggle options with Space or Enter and activate Continue to confirm. Confirming advances to an unanswered question and finishes when every question has a confirmed answer. Navigation stops at the first and last question. Any input disables the initial inactivity countdown for the whole poll. Without input, the poll is skipped after the countdown expires

Server-provided MCP tools are named `mcp__<server_id>__<tool_name>` and registered dynamically. `subagent` is a normal catalog entry in this architecture, backed by run-specific collaborators. Unlike the old package layout, the registry is not a process-wide mutable `TOOL_REGISTRY` constant living inside the tools package.

`bootstrap/run_tools.py` binds `expand_tool_result` to the same run-owned cache used when shortening tool outputs. The complete expansion identifier appears before the retained output excerpts. Background notification requests also carry that run-owned cache, so changing or refreshing the model does not place their full outputs in a separate conversation cache. Each subagent worker uses its own cache and can expand its own shortened results when its role permits the tool. Expansion returns the complete retained text without shortening it again. Identifiers absent from the current cache return a tool error and cannot expose another run's or worker's retained output

### 7.3 Argument validation and error handling

`infrastructure/tools/runtime/arg_validation.py:validate_and_normalize` is the common source of shape validation. It handles JSON Schema constraints, parsing of stringified arrays/objects where declared, normalization of optional `null` placeholders, primitive coercion for declared integers/booleans, and insertion of schema defaults. A `default: null` annotation does not fill a missing argument unless its schema accepts `null`. Tool descriptors can mark string arguments and string-array items as nonblank. The runtime rejects whitespace-only values after JSON Schema validation without exposing a regex constraint to models. Prepared validators use a bounded cache keyed by the ordered content of the effective schema. Each cached validator owns its schema snapshot, and each call normalizes its arguments and copies mutable defaults independently. Argument relationships not expressible in JSON Schema, such as the order of two calendar dates, can be checked after normalization and schema validation. Semantic validations that require filesystem contents or runtime state belong in the handler or its application service.

Do not repeat argument schema validation separately in each tool. Failure should return a meaningful tool error and must not be silently converted into a successful result. For tools that require permission, the executor consults the permission policy after checking availability and validating arguments. Terminal previews preserve rejected patch items without treating them as objects, so schema errors remain visible and available to the model instead of aborting the turn

### 7.4 Files, patches and command execution

The file tools operate relative to the run's effective working directory. Hidden filenames are resolved exactly, so a missing `.env` is never replaced with `.env.example`. `read` supports text, images, PDFs, DOCX, PPTX, Jupyter notebooks (`.ipynb`, format v4), CSV/TSV and Excel workbooks in `.xlsx` and `.xlsm` formats. Format matching is case-insensitive. Plain text is accepted for explicitly supported extensions, including systemd `.service` units, for supported configuration filenames, and for files without an extension that do not start with a dot. Unknown formats are rejected before reading their contents, and the error lists supported formats and filenames. Notebook reads show cell sources in notebook order under one-based `Cell N:` headings, without execution outputs, metadata, or per-line prefixes. Pagination counts rendered lines, including cell headings and blank separators. Legacy `.xls` and binary `.xlsb` workbooks are unsupported. Convert them to `.xlsx`. `read` applies a zero-based `offset` as the number of lines to skip in the complete extracted text or sorted directory listing, with `limit` setting the number to return. The defaults are offset 0 and limit 1000. Output line numbers and resource-effect ranges remain one-based. The compact terminal summary uses the read resource effect to display the actual inclusive line range. Empty sources display zero lines. CSV/TSV and Excel extraction does not omit middle rows. Selected read results are sent intact to main agents and subagents regardless of character count. Plain-text `read` retains only the requested lines while scanning the source to preserve exact total line counts. `grep` prunes hidden and excluded directories before descending, reads files line by line, and stops reading once its match limit is reached. `patch_file` applies explicit `patches` entries with find/replace data and reports failed hunks rather than assuming approximate replacements are safe.

The result header for a partial file read shows the number of returned lines and the total, for example `20 lines of 100`

Created-file and patch previews align their line-number gutter with the summary text and reserve `spacing.file_preview_right_margin` unstyled columns on the right, including when source lines wrap. The default margin is four terminal cells. The theme also controls `spacing.tool_summary_indent`, `spacing.tool_summary_gap`, and `spacing.file_preview_line_number_gap`. Use `limits.patch_side_by_side_min_width` to set the minimum terminal width for a two-column patch preview. Patch previews prefer the nearest compact structural block, including multiline Python expressions and nested control blocks. Unchanged context is limited to six lines for small changes and grows with the change size up to twelve lines per hunk. Large constructs use a local window instead of displaying an entire enclosing function. Changed lines are never truncated by this context budget. By default, replacement lines underline changed fragments in both inline and side-by-side previews, including across wrapped rows. Standalone added and deleted lines keep their usual line colors without underlining. Comment-only changes, Python docstring changes, complete declarations, and formats outside the supported code extensions retain their existing context-free previews

Agent shell commands are executed through the tool permission path. Commands can be foreground or background and can inherit the workspace's local virtual environment where configured. For a destructive agent command, the relevant permission and cancellation semantics still apply. File/shell operations in a subagent use the subagent's effective workspace path

Terminal input starting with `!` executes all remaining text directly as one shell command without calling the model, adding conversation context, or mirroring it to Telegram. Direct user commands do not go through the agent shell tool's permission or filesystem policy. Input history retains the command. Spaces, quotes, pipes, `&&`, `&`, redirections, and newlines pass through to the shell. Submission starts execution immediately without joining the agent queue. Empty commands are ignored. Each command runs in a separate managed process in the current workspace with the workspace shell environment. Directory and environment changes do not persist across submissions. Select its task row and press Enter to open the live output menu or Ctrl+X to cancel the process group. Final output, errors, and exit status use the shell result block. Direct user commands bypass model-tool permissions and do not publish background results to the agent

On Windows, foreground/background shell commands and command hooks use `powershell.exe -NoProfile -NonInteractive` with UTF-8 console and Python streams. POSIX shell tools retain Bash. Native Windows utilities that ignore the console encoding require their own encoding option. Windows shell processes are assigned to a Job Object before execution so descendants are owned with the command; cancellation and timeout cleanup terminate the owned process tree through that Job Object.

Windows credentials and the Telegram token database use protected current-user DACLs. JSON replacement retries transient Windows sharing violations for a bounded interval and propagates persistent failures. Runtime directories use junctions when symlinks are unavailable. File targets cannot be silently omitted and require Developer Mode or symlink privilege

Windows terminal startup enables VT processing where supported. Poll timers use console key readiness rather than socket-only `select`. The default editor is Notepad, path completion accepts backslashes, clipboard copying uses Unicode PowerShell input, and desktop control uses Win32 input events. Focus tracking remains unavailable for prompt-toolkit's Win32 input backend, which has no VT100 parser hook

Long paths require both Windows long-path support and a long-path-aware Python executable. Configured MCP/LSP servers must use commands installed for the host OS. Windows Python CI collects the test suite and runs focused Windows shell-effects and CLI regression tests on Python 3.10–3.12 without building Rust. Native Windows CI is still required for platform-specific behavior; portable mocks and Linux runs do not establish native Windows correctness.

### 7.5 MCP and tool availability

`infrastructure/tools/mcp_client.py` starts configured stdio MCP processes or connects to Streamable HTTP endpoints, queries tool lists, and registers dynamic handlers with the active registry. An unavailable MCP server does not make all built-in tools unavailable. Models only see the schemas currently registered, allowed, enabled, and exposed by the turn catalog. See [section 14](#14-mcp-and-lsp) for discovery, configuration, and language-server integration

## 8. Modes, plans, and permissions

### 8.1 Agent modes

`core/models/mode.py` defines the three public modes. Cycle through them with `Tab` in the terminal or select the mode in the Telegram frontend.

| Mode | Intent | Tool behavior |
|---|---|---|
| `agent` | Normal implementation | Full enabled tool catalog subject to permission decisions |
| `planning` | Investigate and plan | Read/search, planning, consultation and background-task inspection or cancellation via `tasks`. File modification and shell are excluded |
| `swarm` | Coordinate work through Python workflows by default, with direct tools for simple requests and scoping | Common Agent tools plus `workflow`, without `subagent` |

Tool policies apply at both schema and execution boundaries. Agent exposes `subagent`, Swarm exposes `workflow`, and neither tool is available in Planning or to workers. Disabling a tool in `/tools` is separate from mode selection

### 8.2 Plans

`application/planning/service.py:PlanService` owns plan operations over a `PlanRepository`. Plans contain a goal, steps and statuses (pending, in progress, done, skipped). The native `plan` tool supports creating and editing the active plan, adding/removing steps and updating progress. The repository persists the active plan in session data. The terminal restores its live panel immediately on resume or when switching to a saved session, without waiting for another message. Plan changes are surfaced as typed events and as a terminal panel that can be expanded through `/plan`.

Manual, automatic and agent-requested history compression append the complete active plan, its goal and every step status to the saved summary. Compression preserves the session's `.plan.md` file and republishes the active plan to keep the live terminal panel available

Repeated binding of the same session preserves the in-memory plan, including completed progress. A continuation without an in-memory plan restores it from the current session repository, including after background work or a session switch

The terminal omits `plan` command and result blocks from static scrollback and transcript replay. Updates remain visible in the live plan panel, and completion preserves one final plan snapshot

Plan updates are stateful operations, not text that should be re-parsed from model prose. `create` requires at least three steps. Update step references are resolved before any changes are applied. `add_step` requires a title and accepts an optional one-based insertion index and status. `remove_step` requires a single one-based index. Both actions use the shared argument validator before changing or persisting the plan

### 8.3 Permission decisions

`infrastructure/configuration/permissions.py` implements `ask`, `allow` and `deny` decisions with three scopes:

- `session`: current session only
- `process`: current process
- `forever`: persisted in configuration

Explicit tool decisions and a wildcard `*` are supported. Session choices take precedence over process choices, which take precedence over persisted choices. The permission assessor creates a typed `PermissionRequest`; application permission policy and frontend interaction then approve, reject or prompt. `/permissions` manages saved choices. `run --allow-all` adds a process-scope wildcard grant, so it is inappropriate for untrusted repositories or unknown prompts.

Resetting one tool to `ask` in `/permissions` requires confirmation for that tool even after **Allow all**. The wildcard rule continues to apply to other tools. The `/permissions` list, decision counts and per-tool bulk grants exclude `finish`, `compress_history` and `poll`, which do not require permission checks

### Filesystem isolation

`/sandbox` saves one filesystem policy in `config.json` for runs using the same data root. Choose **All folders** (default), **Current folder and subfolders only**, or **Specified folders and their subfolders only**. In the last mode, separate existing directory paths with semicolons. Relative entries are resolved against the current workspace when saving, and the workspace itself is not allowed unless explicitly included. Settings apply to new calls in the running terminal and to subsequently started processes. Jobs already running retain their launch policy. `/permissions` and `run --allow-all` cannot override a filesystem restriction

Native file and document tools and Telegram file sending check resolved targets, including symlinks and embedded image paths. Subagent tools inherit the parent workspace rather than treating a different execution directory as an additional allowed folder. MCP tools, Python workflows, URL fetching, saved-session search and skill loading are unavailable in restricted modes, and pre/post tool hooks do not run. Direct user `!` commands and host-managed application data, such as session and plan storage, are outside the tool filesystem policy

Restricted shell commands, including background jobs, require Linux with Bubblewrap and user namespaces. The shell sees the allowed folders, read-only system executables, libraries and shared resources, and a private temporary directory, with no access to the host network or process namespace. If the workspace is not allowed, use absolute paths from the allowlist. If Bubblewrap is unavailable or cannot start, the command does not run outside the sandbox

### 8.4 Hooks

Hooks run at `PreToolUse`, `PostToolUse`, `UserPromptSubmit` and `Stop`. Configuration is loaded from `hooks.json` by `infrastructure/hooks/config.py`; matcher groups can select tools or supply a simple conditional filter. Hook implementations support a local `command` or an `http` URL with optional headers, timeout and asynchronous execution.

The hook payload describes the event and its context. Command hooks read JSON from stdin and can return structured JSON or an exit status; a blocking hook can reject an action or request continuation. Hooks are powerful external code and should only be installed from trusted sources. They cannot replace the primary permission policy or the application-level tool schema checks.

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "shell",
        "hooks": [
          {"type": "command", "command": "python /path/to/check_tool.py", "timeout": 10}
        ]
      }
    ]
  }
}
```

### 8.5 Background work and approval boundaries

Running a command in the background does not bypass permission assessment. Follow-up completion messages are generated by the runtime and must never be treated as confirmation from the human. `poll` explicitly asks for user input in interactive frontends. In headless mode it returns an error instead of waiting for an answer

## 9. Subagents and swarm orchestration

### 9.1 Architecture

Agent's `subagent` and Swarm's `workflow` share model routing, role settings, worker execution and progress. The workflow host runs a separate Python process and receives SDK requests on a private run-scoped channel distinct from stdout and stderr. The child does not inherit the provider client, agent context or credential environment variables. Python still runs with the user's permissions and is not a sandbox. The child uses the same Python interpreter as the host and loads the SDK from the package

Agent workers and Swarm tasks without a response schema use their role's final-answer contract. A Swarm verify worker without a schema returns its report to the host, which assesses the existing `CHECKED`, `GOAL` and `OUTSTANDING` contract without automatically retrying the task. A single final period in a GOAL criterion does not affect text matching. Criterion IDs, wording, and observed checks still matter. Worker cancellation, API failures, wall-clock and context budgets still apply

For workers using role reports, textual `tool_uses` batch envelopes and line-leading XML tool-call markup are rejected at the worker model-stream boundary before their arguments enter task output or final-answer validation. This includes `tool_call`, argument tags, and `function_calls`/`invoke`/`parameter` markup with or without the `antml:` prefix, including fenced output and tags split across streaming fragments. The active stream is closed and the worker receives a native-tool-call correction. Two correction attempts are allowed, then the worker fails explicitly with a tool-protocol error instead of consuming an unbounded malformed response or reporting missing final-answer headings. Textual envelopes are never executed as tools. Ordinary JSON, unrelated XML and inline explanations of tool syntax remain prose

Workers have no research-call limit or research-progress stop condition. Implement, verify and merge receive no progress reminders during investigation. Scouts retain their separate duplicate-call guard and reminders to return findings. Tools remain available until normal completion, cancellation, failure or a wall-clock or context budget is reached

Each task has its own model conversation, prompt, execution state, result and cancellation handle. It does not inherit the main dialogue history. A run can execute at most **100 tasks**, with at most **30 tasks running simultaneously** per run. The runtime setting `subagent.max_concurrency` defaults to 30 and can lower this cap. Higher or nonpositive values use the hard cap of 30. Explicit dependencies automatically transfer completed reports to successors. Phase barriers only order execution and do not invent dependencies

Scout tasks accept an optional boolean `code`, defaulting to `false`, in both agent and swarm modes, including user roles based on scout. Scouts are instructed to stay within the assigned scope, use narrow searches and avoid rereading. The runtime rejects identical tool calls but imposes no cumulative tool-call cap and keeps role-enabled tools available in subsequent model requests. Wall-clock and context budgets still apply. Three consecutive batches without an executable new call stop the worker with `budget:scout_stalled`. Source expansion for `code:true` happens separately after the final answer. With `code:false` and no response schema, the scout is instructed to provide a detailed textual answer without unnecessary source code. Only the standalone `FINDINGS` heading is required and checked. Instructions and format corrections do not mention the other mode's headings, and source expansion is disabled

Use `code:true` to obtain all source code needed for an implementation task, including related tests and imports. The scout is instructed to select complete logical blocks with decorators, full signatures and bodies, without cutting statements or definitions, and to include relevant callers and callees for an end-to-end trace. Large classes can be represented by their declaration and relevant complete methods in separate ranges. This mode requires standalone `FINDINGS`, `CODE` and `IMPORTS` headings. `FINDINGS` is a brief summary of at most five sentences, while `CODE` contains only exact `path - N:M` entries with inclusive one-based ranges. Malformed CODE entries trigger a format correction. Before saving or delivering the final report, the runtime reads those ranges through the normal read-tool permission path in the scout workspace and replaces each reference with a `path - N:M` heading and a fenced source block. Read failures are shown explicitly instead of inventing code. The same expanded report reaches dependent workers and the main agent, including scouts whose results have already been consumed by successors

### 9.2 Roles and model routing

A public task selects `scout`, `implement`, `verify` or a user role based on those contracts. The default is `implement`. The internal `merge` role is not selectable

| Role | Goal | Default model route |
|---|---|---|
| `scout` | Return detailed textual findings by default, or runtime-expanded source ranges with `code:true` | Helper, else main |
| `implement` | Make changes against acceptance criteria | Helper, else main |
| `verify` | Independently assess outcome and run checks | Helper, else main |

The shared role capability matrix supplies default tool sets, overridden by each role's configured tools for both schema exposure and execution. Scout has read, grep and web search. Implement has read, grep, shell, patch_file, create_file and expand_tool_result. Verify has read, grep, shell and expand_tool_result but no file-editing tools. Merge is reserved and cannot be scheduled explicitly

An explicit pair of concrete `model` and `provider` IDs overrides default routing. Always specify `"model":"default","provider":"default"` to use the configured role profile and default route. Missing fields are filled by the shared validator. The automatic integration verifier also uses the verify role profile. Task model shortcuts `"main"` and `"help"` are rejected. Worker role prompts are bundled in `resources/bundle/agents/<role>/AGENT.md`. User roles inherit a `scout`, `implement` or `verify` pipeline and answer contract and are selected by name in the task's `role` field. `/agents` separates system and user roles and configures tools, default model and reasoning effort for each role. Role model selection opens the same searchable, pinnable catalog as `/models` without changing the main agent model. Select `default` to restore role routing. Optional task `effort` accepts `default`, `low`, `medium`, `high`, `xhigh` or `max` and overrides role effort. With no explicit task or role effort, `default` is not sent to the provider, including when the main agent has a global effort configured. Delegation instructions live in `SUBAGENTS_AGENT` and `SUBAGENTS_SWARM` in `resources/prompts/base.py`. The active guide is included in the initial system prompt and mode-switch notices carry the complete new instructions. No subagents skill activation is required. Subagents cannot load skills themselves. In both agent and swarm modes, the main agent loads any required skill and passes the relevant instructions in the task prompt or, for swarm, the shared phase brief

### 9.3 Input forms and dependencies

Agent mode accepts one task:

```json
{
  "prompt": "Inspect the authentication code and identify defects",
  "role": "scout",
  "label": "Auth audit",
  "model": "default",
  "provider": "default"
}
```

Swarm accepts only `{"workflow":".necli/workflow/repair_parser.py"}` or `{"workflow":"wf-a72d8499fd2c4dd0"}`. The script defines all settings and orchestration. Absolute paths must resolve inside `.necli/workflow/` in the current project. Both forms read the current source file and update the saved copy after approval without changing the ID. Starting by ID reads the original registered path and executes it in the current project. If the source is missing or unreadable, the run fails instead of using the saved copy. Each start gets a new run ID and replays Python from the beginning. Successful tasks are reused when their position, specification, dependencies, project, and isolated Git base match. They are saved as they finish, even if the run later fails or is cancelled. Errors, skipped tasks and cancelled tasks are not cached. A verify task that ran successfully can still carry a cached `fail` verdict. Editing the approved script bytes starts a new cache generation, including when reverting to a previously used version. Changing other files does not by itself invalidate shared-checkout results. Replaying a shared task does not repeat its side effects. An isolated task uses a fresh worktree at the saved commit if the commit still exists. Publication runs its independent review again

Swarm instructions make the main model the architect and coordinator. Direct work is limited to conversation, simple lookups, initial scoping and a localized edit with an obvious solution and check. For a new product, a cross-component change, a batch or a multi-part investigation, the coordinator writes the workflow before changing project files. This is a model instruction, not a tool restriction

The coordinator defines shared contracts and assigns independent outcomes to parallel workers with disjoint file ownership. Tasks use configured role routes unless the user specifies otherwise. Scouts investigate missing facts, implementers make changes and run local checks, and a read-only verifier exercises the combined behavior in a later phase. Isolated publication includes its own review. The workflow retains accepted results and routes only unresolved findings back to their owners within a retry budget. The coordinator answers from the evidence without repeating checks

Write deterministic orchestration: use fixed inputs or results from the workflow, not random values, system entropy, clocks, or run-specific IDs to drive task selection. The Python runner rejects supported random-generator imports and calls, including `random`, `secrets`, random UUIDs and OS entropy functions. This is a workflow check, not a sandbox or proof of determinism for arbitrary Python or external programs

```python
from necli.workflow import Agent, Task, Workflow, WorkflowFailed

async def run(workflow: Workflow):
    implementer = Agent(role="implement")
    verifier = Agent(role="verify")
    feedback = "Reproduce the failure"
    for attempt in range(1, 4):
        async with workflow.phase(name=f"Repair {attempt}", brief="Preserve the public API") as phase:
            change = await phase.run(task=Task(agent=implementer, label="Repair parser",
                prompt=feedback, acceptance=("Malformed input is rejected",)))
        if change.status != "ok":
            raise WorkflowFailed(change.error or "Implementation did not finish")
        async with workflow.phase(name=f"Review {attempt}") as phase:
            review = await phase.run(task=Task(agent=verifier, label="Review parser",
                prompt="Run the targeted parser tests", depends_on=(change,)))
        if review.status != "ok":
            raise WorkflowFailed(review.error or "Verification did not finish")
        if review.verdict == "pass":
            return {"attempts": attempt, "review": review.task_id}
        feedback = review.report
    raise WorkflowFailed("Review rejected every attempt")
```

Use `await phase.parallel(tasks=[...])` to run independent tasks in one batch and get results in input order. A phase's optional `brief` goes to all its workers. For a parallel batch the runtime releases other workers after the lead worker's first model response or earlier termination, within the configured limit. `depends_on` and `workspace_from` accept only completed `TaskResult` objects from earlier phases of the current run. `depends_on` passes reports, acceptance and change details, and skips the dependent task if predecessor execution failed. It does not inherit files. `workspace_from` inherits committed implementation files in isolation without adding their reports. Implement requires nonempty observable acceptance criteria, and `code` applies to scouts only

Set `Task(schema=...)` to replace the role report format with a JSON Schema for that task. For example, `schema={"type": "array", "items": {"type": "string"}}` requests a list of strings. Objects, arrays and scalar JSON values (including `null`) are supported. Schemas default to Draft 2020-12 and may use local references. The host checks the schema before launching the batch. Workers can still call their usual tools. Invalid final answers receive a validation error and a chance to correct the answer in the same conversation. After five invalid answers the task returns `status="error"` and the last validation error

For a successful structured task, `result.output` contains the validated Python value and `result.report` contains the JSON text. Both are saved in the task record, and dependent workers receive the JSON text. Check `result.status` before reading `output`, since `None` can also be a valid JSON value. Without a schema, `output` is `None` and `report` keeps the standard role format. Do not combine a schema with `code=True`. For a structured `verify` task, `verdict` is `None` and `criterion_results` is empty: the workflow interprets its own schema. The separate review required for isolated publication is unchanged

The live progress row below the terminal input shows the source filename without `.py`, whether the workflow was launched by path or ID. After Python and Git finalization, successful tool output contains only the value returned by `run(workflow)` (or the `summary` passed to `workflow.complete`). Strings are delivered verbatim and other values as JSON. Returning nothing yields `null`. Worker reports remain archived rather than being appended to the output. Run metadata retains the workflow ID, run ID, status and report path. The data root holds one `workflow.py` and `manifest.json` per ID and `results/<run-id>/run.json`, `tasks/<task-id>.json`, `stdout.log` and `stderr.log` per run. Successful checkpoints are stored under `cache/<generation>/`. A replayed task's record identifies the original task in `cached_from`. Reports include the SHA-256 of the executed bytes, not a copy of the script. Cancelled and failed runs preserve completed task records. The existing permission policy controls Python execution. Denial neither executes the snapshot nor updates the saved copy

### Explicit implementation checks

The main agent can launch `verify` or a verify-based user role in agent and swarm modes. In swarm mode, place review in a later phase and use `depends_on` to receive implementation results, changed ranges and acceptance criteria with their original IDs. In isolation, `verify` must reference the same implementation tasks in `depends_on` and `workspace_from`. The host rejects a mismatch before launching the batch. Dependencies on other roles belong only in `depends_on`. In agent mode, supply the context and acceptance criteria directly in the verifier task

Implement finishes independently of verification. In Swarm, a result's `status` is `ok`, `error`, `skipped` or `cancelled`. With the default report format, verify separately returns `pass` or `fail`, plus per-criterion results. `pass` requires successful execution, complete positive criteria and an observed check. Otherwise the overall verdict is `fail`, including when evidence is missing. A criterion without a valid verdict is reported as `fail`. The script decides how to react, without automatic retries

### 9.4 Shared vs isolated workspaces

The default is a shared working directory. Parallel implementations must own disjoint files, including tests. A failed run does not roll back shared edits

Call `workflow.configure(isolate=True, start_from="latest")` before the first phase to pin a Git base and create separate task worktrees. `latest` uses the last published handoff, or the checkout HEAD if none exists. If the checkout HEAD is not an ancestor of the saved handoff, `latest` fails and the caller can explicitly use `working` to start from the checkout HEAD. The current project must have an existing Git commit. Omit `start_from` for shared work. An isolated task without `workspace_from` starts from the pinned base, and an inherited candidate can contain commits from an earlier attempt

Return `workflow.complete(publish=(change,), summary={...})` to integrate only the selected successful implementation snapshots with committed changes. A plain return does not publish. A separate verify worker checks the combined code before a compare-and-swap updates the handoff. Failed integration, review or cancellation before publication leaves the handoff unchanged. Publication updates the internal Git handoff ref without modifying the user's working tree or HEAD. Clean temporary worktrees are removed when no longer needed. Dirty or cancelled worktrees can be recovered using the run's recovery report

Scout and implement must not use Git. Verify permits read-only Git inspection with the same explicitly listed options for status, diff, log, show, rev-parse, merge-base and ls-files as merge, including in authorized dependency worktrees. Repository-changing operations remain forbidden for verify. Merge commands are restricted to its assigned merge worktree. Merge permits `git merge --no-ff --no-edit subagent/<branch>`, ordinary `git commit --no-edit` or `git commit -m <message>`, staging with `git add`, and explicitly listed inspection options for status, diff, log, show, rev-parse, merge-base and ls-files. Unlisted options, history rewriting, alternate Git directories, shell chaining and variable or command expansion are rejected. Staging paths cannot be absolute, traverse a parent directory or name `.git`

This filter is defense in depth, not a security sandbox. Arbitrary interpreters and scripts can invoke Git indirectly, and shell commands can modify files despite read-only role instructions. Runtime checks reject dirty verification worktrees but do not replace process isolation

### 9.5 Time and context budgets

`application/agent/subagents/scheduler.py:subagent_budgets` currently returns a budget of **500,000 active-context tokens and one hour** for a one-task run, and **1,000,000 tokens and two hours** for a multi-task run. There is no fixed iteration count in this helper. These are execution budgets, not promises about model context support, price or duration. In Python, subagents allow at least 180 seconds for model connections and response reads, including configured router deadlines and `stream_idle_timeout`. Longer configured waits are preserved where the transport permits them. The stream idle timer resets on each chunk, so it does not cap an active stream. A stream that never delivers a chunk is retried at most twice. The main agent's timeouts are unchanged

Results and progress are persisted per run under the resolved data root's `subagents/` directory. Terminal overlays expose task activity; `/tasks` exposes completed subagent runs. Worker tool and activity events stay out of the main-agent transcript and main-agent working counters. The working status aggregates their request and tool-call counts in a separate subagent row. Subagent progress is delivered through run-scoped subagent events. Background subagent execution uses the same supervisor completion/notification path as background shell work. Cancellation preserves worktrees with uncommitted changes or an uncertain clean state and records them in `recovery.json` and `RECOVERY.md`. Startup cleanup deletes expired status and artifact directories after 14 days without checking recovery reports, but does not delete project-local worktrees. Recover the reports before they expire and remove retained worktrees manually after recovering their changes

## 10. Sessions, history, context, and usage

### 10.1 Session model and persistence

`application/sessions/` owns the session aggregate, transcript and usage accounting. `infrastructure/persistence/sessions.py` implements the stored-session repository. Session directories are created under the runtime data root and contain history and summary data; optional planning and note files belong with the session.

Messages are appended synchronously to `journal.jsonl` with any token corrections to previous messages and flushed with `fsync` before their producers continue. The run-owned recorder remains connected when frontend event sinks or sessions change. It records each main-agent tool start before dispatch and each result before the tool batch completes, completed model responses before deferred execution, and changing streamed text and reasoning at ten-second intervals. Native calls executed during streaming use the same recording boundary. Subagent tool starts, results and per-response usage update the live session immediately without becoming main-agent messages. They share a batch of ten records per session, synchronized with one journal `fsync`. Pending records are also committed before main-agent journal writes, run completion, full saves, and session loads, listings or statistics requested through the same session service. A crash can lose the records still in memory or being written when it occurs. Continuity notes refresh when the main dialogue changes rather than on every worker event

Subagent completion writes the finished task and frontend logs from a detached copy on a worker thread. Once those payloads are durable, a single journal checkpoint publishes their references. The interface can show that the workers have stopped while this write is pending. Their results are delivered to the parent only after publication, and a write failure is reported instead of acknowledging the archive. A full session snapshot is not required at this boundary

Full saves, including compression, publish `history.json` atomically with the last applied journal position. Compaction retains unresolved main-agent activity, subagent completions not yet included in the manifest, and records beyond the snapshot position, including appends made while an archive is being restored. Replay does not reapply worker records covered by the snapshot, even if compaction was interrupted. Loading merges journaled messages without duplicating records already in the snapshot. If distinct messages share an ID, recovery assigns a new ID to the later message without discarding it. Loading also recovers partial responses and individual tool outcomes. An unfinished worker tool remains an attempt with an unknown outcome and is not rerun. A partial final journal line does not discard earlier committed records. After successful compression persistence, the aggregate retains message IDs, order, accounting metadata, compression boundaries and the active tail, while compressed message content, reasoning, attachments and tool payloads are read on demand

`search_sessions(query, date_from?, date_to?, limit=20, offset=0)` performs read-only, case-insensitive literal search across saved user and assistant messages from all projects, excluding the active session. The query must contain non-whitespace literal search text. Local argument validation rejects whitespace-only queries even when date bounds are supplied. Both dates use `YYYY-MM-DD` and filter the message's local calendar date inclusively, not the session creation or update date. Either bound may be omitted. Matches are ordered by message timestamp, newest first, with deterministic identifier tie-breaks. Each match includes session metadata, message ID, role, timestamp, an excerpt of up to 600 characters plus truncation markers, and a `history.json` path that the existing `read` tool can open. The maximum page size is 100 and offset is bounded at 100000. Results indicate whether another page is available. Unreadable or malformed archives produce explicit warnings without preventing other sessions from being searched. A missing archive root returns no matches, while other root access failures return an error. Search maintains a derived `search.sqlite3` index under the session root. The first search reads existing archives, while subsequent searches check file modification times and sizes and reindex only changed archives. Removed or unreadable histories cannot return stale cached messages. Search reads committed journal messages alongside snapshots and refreshes its index when either file changes. It does not migrate session aggregates or rewrite archives. The terminal heading shows the query in parentheses using the standard tool renderer. It is available in agent, planning and swarm modes through the shared terminal, Telegram and headless composition, but is not exposed to isolated subagents

Each record carries a role and content plus execution metadata where appropriate. Message records and canonical tool events remain distinct from the provider's active message buffer. The interactive frontend can resume stored sessions via `--resume` or `/sessions`; `/branch` forks conversation history into a separate session and `/new` starts fresh. Restored tool results support replay without rerunning historical commands. Each outgoing request includes the current system prompt independently of historical system notices and compression summaries. Historical notices before tool calls or results remain in the restored context

Large terminal histories restored with `--resume` or `/sessions` offer full replay, a recent tail with a soft one-million-character text budget, or no history display. The choice appears before loading the session, saving the previous session, or preparing model context. Storage file sizes identify potentially large histories without reading their contents. Tail measurement runs only when the tail is selected. Clean saved sessions are not rewritten on load. An unfinished journal is committed before incremental recording resumes. The last option clears the replay store without reconstructing or printing any archived messages, leaving the terminal clean while retaining the model context. The estimate uses string lengths, including reasoning and structured tool payloads, without tokenization or rendering the skipped prefix. The tail is the default and is also used when the selection is dismissed with Esc or Ctrl+C. Whole messages and required preceding tool calls can exceed the budget. A replay notice identifies the hidden message count, and Ctrl+O applies its separate rendered-character budget within the selected range. This selection does not mutate the session archive, compression boundaries, or model context. Optimized storage reads the compact manifest and active tail, not every archived payload. Replay reconstruction reads selected messages and keeps derived terminal payloads disk-backed, including Ctrl+O expansion

### 10.2 History compression

`application/sessions/compression.py:CompressionService` records compression boundaries rather than simply deleting old messages. A compression summary can replace the old prefix for future model input, while archived session messages remain available for review and the active tail can be preserved. The record keeps the boundary message ID, compression type, round count, model, and summary. Full compression and partial compression share validation that prevents inconsistent boundaries. Compression round counts and boundary validation exclude synthetic runtime events, matching user-round accounting

`history.json` is the canonical manifest. Archived message and completed-worker payloads live in immutable, content-addressed JSON files under the session's `payloads/` directory. References are repository-owned and uncached. There is no additional archive index to rebuild. Each new payload file is synchronized before its rename. On platforms that support directory synchronization, the payload and session directories are synchronized once per batch before atomic manifest replacement, and the manifest directory is synchronized before journal compaction. On Windows, the directory synchronization step is skipped. The live aggregate is updated only after the full save and journal compaction succeed. An interrupted publication can leave unreferenced payload files. Old inline JSON archives are converted during a successful save, preserving their message IDs, ordering, compression records and full text. A branch copies referenced immutable files into its own directory before publication, so deleting or editing its source does not affect the branch

Session snapshots copy compact archive metadata without reading archived payloads. After persistence, archived messages are merged into the live history by message ID, preserving messages appended after the snapshot and the identities of active messages. Continuity notes are generated from the latest summary and active messages instead of scanning the compressed archive. Explicit file-tool reads of `history.json` resolve its references into the complete JSON view. Exports, search, statistics and full or tail replay retain their existing contracts. The search SQLite database remains a derived, rebuildable index rather than an archive source

Completed task inspection runs retain compact metadata and immutable archive references instead of worker calls, output, results or cancellation controls. `tasks` reads the requested completed run, or all completed runs only when requested, without keeping the result as a permanent cache. Completed session activity, CLI worker buffers and Telegram worker details are unloaded after saving. Finished CLI trackers are removed from the projection. An already open worker log reads the saved payload rather than keeping the original live buffer contents. The archived task overlay keeps only its selected worker and releases the prior buffer and formatted lines on navigation or close. Terminal replay payloads are stored as derived disk-backed data after compression and rebuilt from the canonical session archive when reopening. Compression persists a detached history snapshot and prepares the new model context off the terminal event loop. The terminal switches model context only after the save succeeds, then archives the replay batch and lays out the summary off-loop before printing it. The terminal still accepts input during these operations and the agent waits for them before continuing

`/compress` runs a model-assisted summarization flow. Its prompt requests a detailed engineering handoff rather than aggressive shortening, retaining per-file implementation changes, decision rationale, constraints, validation results, and pending work without a fixed word target. The existing Markdown section structure is preserved. Automatic context-safety compression uses the same prompt, is separately configured by the autoprune settings, and can select a helper route. Manual and automatic compression display an animated indicator with the current attempt in the terminal UI and print the full summary after it has been successfully applied. A queued `/compress` waits for the current agent turn and its background work to finish. Automatic compression generates its summary in the background and applies it at a completed turn boundary before the next model turn. Other automatic pruning operations do not print static terminal notices, while their events and diagnostics remain available. During manual or automatic summary generation, the first Ctrl+C displays a cancellation confirmation and the second cancels the model request without retrying, changing history or interrupting the main task. Both compression paths make at most three summary-generation attempts per operation. Exceptions and empty summaries count as failed attempts. After three failures, the active history and existing compression boundaries remain unchanged. Automatic compression does not restart for the same round after exhausting its attempts. Compression changes the model's next prompt, not the historical amount of tokens already billed

### 10.3 Pruning and token efficiency

`application/context_pruner.py` and `application/autoprune_policy.py` remove obsolete or repetitive context from outgoing requests where configured, while retaining recent relevant content. Policies cover repeated reads, old tool output, large context windows and optional model compression. `/autoprune` exposes feature switches and thresholds; capability-based profiles allow pruning to differ for models with and without prompt caching.

Pruning applies to **provider request context**, not to the user's persisted conversation transcript. A previous file read can therefore still be available in the session archive while its full content is absent from a later model request. Avoid assuming that a message displayed in terminal history must be resent forever.

### 10.4 Tokens, cache and cost

`application/sessions/accounting.py`, `infrastructure/session/tokens.py` and `token_counter.py` handle usage and estimates. The application records input, output and cache-related usage, with the provider's reported usage preferred when available. Estimated token counts and configured price metadata are approximations and can differ from actual vendor billing.

The active working view, provider/model status, `/stats`, session previews and reports may show different aggregates because they cover different scopes: current turn, current session, auxiliary subagents, or historical sessions. Displayed input counts exclude cache-read tokens, which appear separately with `♻`, for example `♻1.46M ↑120K`. This also applies to Telegram, Markdown exports and headless summaries and JSON output. Stored provider usage, context sizes, total token counts and cost calculations retain full input usage. Session totals include billed model responses without visible text, including tool-only responses. With subagent activity, `Working` displays `├ main` and `└ subagents` rows with separate model-request, tool-call and token counters, including persisted completed-turn replay. Without subagents, the single-row layout stays unchanged. The input header separates their input, output, cache-read tokens and estimated costs when terminal width permits, without repeating the combined cost. `/stats` separates main-agent and subagent usage and costs in the current session and historical totals, with separate role/model rows even when both use the same model. The overview uses one content-sized frame with a session summary and active-model context side by side above a shared agent-usage table. It shows estimated total cost, total tokens, turns, session elapsed time, average cost per turn, free context, compression count, cache share and recorded main-agent replies. Input excludes cache reads, and reasoning counts are a subset of main-agent output when available. The overview can use the available overlay height, switches to a compact layout when needed, and transposes the usage table on narrow terminals. Without subagents it omits their row and the duplicate per-agent cost. The turns and history tabs share the overview's content-sized frame, navigation, compact summary, aligned numeric columns and available overlay height. Turns summarize recorded main-agent usage, while history shows one cost-sorted role/model table without repeating role totals above it. Arrow keys select rows, the footer wraps selected-row details, and short windows prioritize the summary and scrollable table. The history period remains switchable with `p`, and zero-cost history omits cost shares. For routers, the selected child provider must be used for usage accounting. Never count a tool result twice merely because it was shown in multiple frontends

### 10.5 Session notes and exports

The `/export` header shows the session token totals and estimated total cost, including subagent usage. Completed working rounds include their status, model, duration, and usage statistics. Success and failure feedback appears temporarily in the dynamic output area with themed text colors rather than visible markup tags

`infrastructure/session/notes.py` manages session-local notes used to retain task context across turns. `/export` copies a Markdown snapshot of the conversation, completed background shell output, and subagent tool calls. Background shell completions are persisted independently of model notification delivery and remain available in restored terminal history and exports. Completed calls are interleaved by completion time, with completion event order breaking ties. Each subagent block shows its model, token usage, arguments, output, and start/end times. Calls without a recorded outcome are included at the end of the snapshot in start-time order. Tool activity is persisted independently of the bounded UI history and does not enter the main model context. Previously copied snapshots do not update automatically. Older subagent archives without recorded tool timestamps cannot provide this timeline. `/reflect` asks a model to review the current session and propose project-instruction improvements; applying changes to an `AGENTS.md` should remain a deliberate reviewed edit

## 11. Skills, agent presets, and prompts

### 11.1 Skills

Automatic context pruning preserves `skill` tool instructions regardless of their age or the presence of execution metadata. The system prompt instructs the agent to reuse skills already present in the conversation context across user turns and to load them only when needed and missing from that context

`infrastructure/skills/filesystem.py:FilesystemSkillRepository` discovers bundled and user skills directly under the respective `resources/bundle/skills/` and runtime `skills/` directories. At startup, entries from a legacy `skills/user/` directory are moved up one level. If a destination already exists, the conflicting entry stays where it is and startup logs a warning. A user skill with the same name overrides the bundled one. A skill contains a `SKILL.md` file with frontmatter and an instruction body:

```markdown
---
name: review-python
description: Review Python changes for maintainability and regressions
---

Inspect changed files, run focused tests, and report concrete defects
```

The agent first sees skill names and short descriptions. Loading a skill delivers its instruction body and absolute directory. Use paths relative to that directory in `SKILL.md`, such as `references/guide.md` or `assets/example.json`. The agent reads only the referenced files it needs, using the ordinary file tools and their existing permissions. Bundled skills ship with their supporting files, including nested resources

In the terminal, invoke `/<name> [arguments]` to run a skill directly. Built-in slash commands take precedence. If the body contains `$ARGUMENTS`, invocation substitutes the supplied text there. Otherwise it appends the text after the instructions. Use `/skills` to manage user skills and activate them for subsequent turns. Its catalog shows user skills only, with activation status, description previews, and a separate creation action. Bundled and plugin-provided skills are still available to the agent and through direct invocation. Skills do not grant any tool or filesystem permissions

### 11.2 Subagent presets

`/agents` has separate system and user role menus. System roles always exist and cannot be edited or deleted. Their execution settings are saved in `.data/agents/<role>/settings.json` without modifying bundled instructions. User roles are stored in `.data/agents/<name>/AGENT.md` under the configured data root, with `name`, `description`, `base`, `effort`, optional `model` and `provider`, and optional comma-separated `tools` in frontmatter. Model selection stores the provider/model pair; selecting default clears it. Legacy model-only roles matching the configured helper model use the helper provider; other legacy models retain normal model resolution. Explicit task models override role settings. An absent tool list uses base-role defaults, while an empty list disables all tools. Global tool availability still applies

`/agents` creates, edits and deletes user roles and configures model, tools and effort for both role groups. System role names and descriptions, base-role choices and default routing labels follow the interface language. Technical role IDs remain visible, while user-authored names, descriptions and instructions remain unchanged. System role details show a localized description instead of the bundled prompt preview. The system verify menu also configures the positive maximum number of automatic checks. It defaults to two and is preserved when other settings change. User instructions supplement the immutable base prompt. The selected tools apply to both schema exposure and execution, while pipeline requirements, Git restrictions and the active final-answer contract remain enforced. The chosen role is snapshotted before execution so later edits cannot change an active task's settings

### 11.3 Custom model-role prompts

Named user instructions are persisted under `prompts/<name>.md` and selected through `/prompts`. The compact menu shows an instruction preview beside each prompt name, marks the active prompt with an icon, and separates **Create prompt** with a divider. Enablement is controlled by the toggle row without a duplicate status below the title. `active_user_prompt` identifies the current file. `user_prompt_enabled` controls injection. Each request reads the current invocation's enablement and selection, then loads the selected prompt from the shared library. Selecting or disabling a role does not affect another running invocation. Editing or deleting a saved prompt changes the shared library for all invocations using it. If a selected prompt is missing, the model uses the built-in role. The application prompt builders (`application/prompts/` and `resources/prompts/`) combine base role, workspace/context details, agent instructions, model policy, and skills. Custom prompts affect how the model is instructed, not the actual architectural or permission boundaries

### 11.4 Project instructions

The project's root `AGENTS.md` is an agent-facing instruction file. It describes repository structure, code conventions and architecture constraints. These rules complement behavioral unit and integration tests. Add or revise rules there when they represent a durable repository contract, and update docs separately when the behavior of the software actually changes.

### Installed plugins

`/plugin` opens immediately even during an active agent turn instead of entering the pending command queue. Selected plugin instructions enter the sequential agent queue so they cannot start a concurrent turn. It opens separate searchable Plugins and Marketplaces catalog tabs, switched with the left and right arrow keys. Both tabs share a frame width calculated from the largest content across both catalogs and limited by the terminal width. Installed plugins show their marketplace in a separate column, or Direct source for standalone installations. Space enables or disables the selected installed plugin and refreshes its status, while Enter opens its actions. Toggling retains the selected row and uses the same skill deactivation and MCP reconnection path as the explicit enable/disable commands. Each tab ends with its add action separated from the list by a blank row, including during search. Selecting a marketplace plugin opens a detail card with its full catalog description, repository link and an explicit Install action. Esc returns to the catalog without installing. Loading catalogs, installing or updating packages, and reconnecting integrations show animated progress. Packages are stored under `<data-root>/plugins`, with an atomically saved `registry.json` and isolated package snapshots. Installation copies local directories or clones Git repositories. It does not install package dependencies

```text
/plugin install /absolute/path/to/plugin
/plugin install owner/repository
/plugin install https://github.com/owner/repository.git
/plugin marketplace add anthropics/claude-plugins-official
/plugin marketplace list
/plugin marketplace browse claude-plugins-official
/plugin install name@claude-plugins-official
/plugin list
/plugin disable name
/plugin enable name
/plugin update name
/plugin remove name
/plugin marketplace remove claude-plugins-official
/plugin run name:instruction arguments
/name:instruction arguments
```

Supported package manifests are `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, and `plugin.json`. Skill-only repositories with `skills/` or a root `SKILL.md` also work. Conventional `skills/`, `commands/`, and `agents/` directories are discovered alongside manifest-declared component paths. Instructions use `plugin:instruction` namespaces and can be invoked as `/plugin:instruction [arguments]` in the terminal (using the actual plugin and instruction names). Markdown agent definitions are exposed as instructions, not additional worker roles. `$ARGUMENTS` is substituted when an instruction is invoked

Claude-style `.claude-plugin/marketplace.json` catalogs support relative package paths and unpinned GitHub or Git URL sources. A marketplace must be registered explicitly before installing `name@marketplace`. Updating a package re-reads its original source and retains its enabled state

Enabled packages contribute stdio MCP servers from `.mcp.json` or manifest `mcpServers`, and hooks from `hooks/hooks.json` or manifest `hooks`. `${CLAUDE_PLUGIN_ROOT}` and `${PLUGIN_ROOT}` expand to the installed snapshot directory. Changes reconnect MCP integrations and affect subsequent skill discovery and hook execution. Disabling or removing a package does not retract instructions already present in conversation history

Compatibility is component-based, not universal emulation of another agent. Unsupported plugin hook events are skipped with a warning without blocking installation of skills or supported hooks. Only `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, and `Stop` hooks execute. Non-stdio MCP transports and pinned external marketplace revisions fail installation explicitly. LSP plugins, external agent execution semantics, installation scripts, and automatic dependency installation are not implemented

## 12. Terminal interface and commands

### 12.1 Shell implementation

`interfaces/cli/ui/shell.py` builds the persistent prompt_toolkit application. Related modules own layout, input editing, overlays, scrollback, clipboard integration, notifications, and terminal width handling. `interfaces/cli/ui/agent/` converts typed events into tool summaries, streaming text, working/status blocks, plan panels, diffs and subagent overlays.

Input remains responsive during long model or tool operations. The command queue serializes agent turns rather than launching overlapping turns against one mutable session. Messages submitted during an active response and ordinary queued commands such as `/compress` stay pending until the agent finishes and no background jobs or subagents remain. Messages submitted during a background pause go to the agent without waiting for that work or the earlier queue, in both the terminal and Telegram. Model turns remain serialized. Background continuations run ahead of the backlog, which then resumes in submission order. Immediate commands and explicit controls that stop or detach the current work do not wait for the backlog. Rendered history can be replayed from the session's event/read model, allowing compact and full views without repeating executed tools

The main input adapts to the terminal size and keeps at least one row and column available for editing. Long drafts scroll with the cursor without losing text. Surrounding UI blocks can give up space in very short terminals, and the mode label disappears when it would crowd out the input. These elements return when the terminal has room again

Streaming Markdown lists do not add a leading blank row of their own. Terminal block spacing supplies the separator before a standalone list. Replay retains the standard Markdown separator, and internal list and code-block spacing remains unchanged

The main agent's base prompt asks for full, visible URLs rather than links hidden behind Markdown labels and specifies `$...$` for inline LaTeX and `$$...$$` for display math. The terminal also renders `\(...\)`, `\[...\]` and fenced `math` blocks. A `math` fence displays one standalone formula. Source line breaks and indentation within an expression fold into a single line that wraps to the terminal width. Explicit row breaks still start a new line. Inline code and other code fences, including `latex`, show literal source. Matrices and aligned equations retain their rows and columns in responses, replay and expanded reasoning. Fractions group compound operands, radicals retain their degree, and scripts use Unicode or explicit grouping. Apostrophes in math denote derivative primes, and transposes written as `x^\mathsf{T}` render as `xᵀ`. Binomial coefficients use `C(n, k)`. Named operators, sized delimiters, modular arithmetic, common accents and upper/lower annotations have text representations. Unknown commands and environments, file inclusions and expressions rejected by the parser remain literal. The terminal renders math notation, not standalone TeX documents or user-defined packages

Streaming Markdown reads the LaTeX converter from its owning CLI projection at render time, including when the converter is bound after stream construction. Deferred reasoning redraws bind that same projection instead of depending on the shell redraw task's context. Native tool preview resets within the same response retain reasoning, which is committed to scrollback before tool output without duplication

Waiting messages appear above the input in a compact block with queue positions and up to four equal-width preview rows. All preview rows share the same background derived from the active theme. Long messages are clipped to terminal width, and older hidden messages are represented by a count. Press Up on an empty input field to return the newest waiting message to the editor. Queue preview fragments are reused across redraws until visible messages, queue length, terminal width, card capacity, language or the symbols used by previews change. Height calculation counts rows without preparing or translating preview content

### 12.2 Keyboard shortcuts

| Shortcut | Behavior |
|---|---|
| `Enter` | Submit input |
| `Esc+Enter` | Insert a newline |
| `Up` / `Down` | Browse recent input history outside completions and overlays. The lower frame beneath the input shows the position and total, such as `13/100`, counting from the newest entry. Returning to the current draft hides the counter |
| `Tab` | Cycle `agent → planning → swarm` outside overlays |
| `Ctrl+C` | Go back or cancel in menus and editors, like Esc. Outside overlays, interrupt work without changing input |
| `Ctrl+D` | Clear all input text. When input is empty, press twice to confirm exit |
| `Ctrl+O` | Switch between compact and expanded replay, with default limits of 100,000 and 500,000 rendered characters respectively, without resetting live output |
| `Ctrl+T` | Start or finish microphone dictation. Insert a deferred transcript if one is ready |
| `Ctrl+X` | Cancel the selected task or subagent when a task row has focus. When an input field has focus, cut the entire field to the system clipboard, expanding every compact paste marker to its original text. Preserve input if copying fails. In task detail overlays, cancel the displayed task |
| `Ctrl+Space` | Refresh completion |
| `@` in input | Start path/file completion where supported |

Input handling also supports terminal clipboard workflows and pasted-image attachments through the terminal UI. Ctrl+V tries an image first, then plain text. Ctrl+P pastes only an image. Images are saved in the active session's repository-owned clipboard directory. Exact clipboard behavior depends on the host system and available clipboard utilities. Pasting 1,000 or more characters into the main input inserts a compact marker. Compact paste markers hide internal identifiers in the input buffer, history suggestions, and submitted-text echo while retaining them internally for full-text restoration. Standard navigation keys work in the input buffer or an active overlay according to focus

The table above lists selected default shortcuts. `/keybinds` edits main-input actions with immediate application and persistence under `keybinds` in `NECLI_HOME/config.json`. Overrides map action identifiers to shortcut strings, for example `{"submit": "ctrl+j", "mode": "f2"}`. Supported notation includes `ctrl+j`, `c-j`, `alt+enter`, `alt+x`, `shift+tab`, function keys and navigation keys. Terminal aliases such as Enter/Ctrl+M and Tab/Ctrl+I are treated as the same key when checking conflicts. Plain typing, Escape, and terminal protocol events cannot be assigned. Empty editor input restores the selected action's default, `off` disables an action, and submission cannot be disabled. Reset restores all defaults after confirmation. Menu shortcuts stay fixed, so Enter, arrows, Escape and editor controls remain available while changing input bindings. Clipboard handlers share the same input registry, and bracketed paste stays independent. Invalid configuration is rejected rather than partially applied

The welcome panel shows the configured dictation shortcut unless the action is disabled

Configure dictation in **`/helpers` → Transcription (Groq)** using the same API key as Telegram. Enter `off` to remove the key for both frontends. Dictation records the local default microphone for up to five minutes. Linux requires `pw-record` and a running PipeWire session. Windows uses `sounddevice` with the PortAudio DLL bundled in its wheel. Audio is sent as WAV to Groq's `whisper-large-v3-turbo`, using the global proxy if configured. Temporary recordings are discarded after use or cancellation

The lower input frame shows recording time, transcription progress or a deferred result. Press the dictation shortcut again to finish recording. Esc cancels recording or transcription, or discards a deferred result when no overlay is open. The transcript goes at the current cursor, without clearing the draft or submitting it. If you have already submitted the draft, switched chats, opened a menu or started typing a command, the transcript waits until you use the dictation shortcut in a regular draft. Remap the `dictation` action in `/keybinds`

### 12.3 Slash commands

Short command feedback, including unknown commands, plan status, export results, and command errors, appears in the dynamic output area for three seconds and then disappears without entering scrollback. A new notification replaces the previous one and restarts the timer. Command listings and other substantive output remain static

The authoritative command list is `interfaces/cli/commands/definitions/catalog.py:COMMAND_DEFINITIONS`, with dispatch and bindings in `interfaces/cli/commands/`. `/help` and completion consume the shared command metadata; do not add menu entries and forget to register the command itself.

| Command | Purpose |
|---|---|
| `/new` | Start a fresh chat/session, clear the terminal and scrollback, and show the welcome panel at the top |
| `/branch` | Fork current session history |
| `/git` | Git status, change inspection and Git actions. Ctrl+B hides or shows the file tree and expands the diff when hidden. Uses the `/ui` diff mode, with inline fallback below 72 diff-pane columns. Side-by-side wraps long lines in full and pads the shorter side before starting the next pair. Each side retains its own file line numbers, with blank number gutters on continuation rows |
| `/mentor` | Configure the model-driven review and repair mode |
| `/sessions` | Browse and search session titles, grouped by pins and activity date. Ctrl+A toggles other projects, Ctrl+P pins, Ctrl+R renames, and Ctrl+D twice deletes. Pin a session to keep it beyond 14 days even when it leaves the 100 most recent sessions |
| `/export` | Export the current conversation transcript |
| `/compress` | Model-assisted conversation compression |
| `/reflect` | Print the full reflection prompt to terminal scrollback, then reflect on the conversation and project instructions |
| `/api` | Manage providers, credentials and authentication |
| `/models` | Choose models and manage routers. Set the number of rounds and the pause between failed rounds for sequential routing |
| `/autoprune` | Configure outgoing-context pruning and compression |
| `/proxy` | Set or disable the global HTTP or SOCKS proxy for provider and Telegram Bot API requests |
| `/permissions` | Review and edit tool permissions |
| `/sandbox` | Choose which folders agent tools can access |
| `/tools` | Toggle tools with configurable availability. Always-enabled tools are not listed |
| `/skills` | Manage user skills. Run any skill with `/<name> [arguments]` |
| `/plugin` | Manage marketplaces and browse, install, enable, disable, update, remove and run plugins |
| `/agents` | Manage subagent presets |
| `/tasks` | Inspect completed subagent work using the same compact log format as the live agent screen |
| `/ui` | Choose themes and configure notifications, blocks, and patch diffs |
| `/keybinds` | Remap main-input shortcuts, disable optional actions, or restore defaults |
| `/statusline` | Toggle the whole status line or its individual elements with persistent settings |
| `/plan` | Inspect/expand the current plan |
| `/help` | Open the command reference |
| `/poke [question]` | Ask the mascot a one-off side question, or show a usage hint without a question |
| `/helpers` | Select helper models and action routes, or configure API keys for Groq dictation and SubQ decisions |
| `/params` | Configure generation parameters and timeouts in a framed panel with right-aligned values, including independent Pro and Fast mode toggles for GPT models |
| `/prompts` | Manage persistent model instructions |
| `/mcp` | Manage MCP servers |
| `/lsp` | Manage LSP servers |
| `/lang` | Choose the interface language |
| `/stats` | View token, cost and session statistics |
| `/insights` | Generate an HTML analysis report or manage saved reports |
| `/copy` | Copy recent assistant output |
| `/tg` | Configure Telegram bridge |

The menu implementation is split among `interfaces/cli/commands/menus/` modules. Standalone configuration commands open the existing section menus directly. `/ui` groups theme selection, notifications, full blocks, and patch diffs. Notifications and diff layout show their current values in the parent menu. Enter toggles notifications directly. The Diff display submenu has separate rows for layout and underlining changed patch fragments. Enter toggles and saves the focused setting in `ui.toml` (`diff.mode` or `diff.underline`); Esc returns to `/ui`. Enabling notifications also sends a test notification. Both the compact/full mode selector and the block checklist use the shared compact frame with right-aligned counts or selection markers. Enter immediately toggles and saves the selected block, keeping the cursor on its row. Space is not used for selection, and no separate confirmation is required. Fine-grained appearance editing, including mascot settings, is performed manually in `ui.toml`, not through terminal menus. `/poke <question>` asks a side question, while `/poke` without arguments shows a usage hint. `/insights` offers report generation and saved-report management. The terminal no longer exposes `/settings` or `/themes`. Telegram retains its separate `/settings` menu

`/statusline` opens a compact menu with a master visibility switch and independent toggles for provider, model, balance or subscription limits, message count, main-agent usage and cost, subagent usage and cost, context usage, Git branch and changes, and the queue summary. Enter immediately saves the selected toggle in `ui.toml` and keeps the cursor on its row. A fictional status preview stays visible above the menu and updates immediately after each toggle. Every enabled section contains sample data, including messages, main-agent and subagent usage, Git, and queued messages, even when the session is empty. The preview wraps to the available terminal width instead of omitting sections. It belongs only to the menu and never replaces or modifies real session data. Escape closes the menu. All elements are enabled by default. The context bar uses usage thresholds of 0%, 5%, 10%, 15%, 30%, 50%, 65%, 80%, 90%, and 100%. Each reached threshold activates one segment at the default width. The first segment is visible at zero usage, five segments are filled at 30%, and all ten are filled only at the context limit. Custom bar widths scale the reached-threshold count proportionally and round down. Actual usage is clamped to the unit interval. All filled segments share one color interpolated between the theme's `success`, `warning`, and `error` colors according to the filled fraction of the bar. Half-filled bars use `warning`, fully filled bars use `error`, and the color stays unchanged while the filled-segment count is unchanged. Empty segments keep their configured muted style. Token counts remain actual values. Turning off the master switch preserves individual preferences. Hidden elements are omitted from narrow-terminal fallback layouts too, without leaving empty groups. Disabling balance or Git also skips their status-line lookups. Notices, recalled-message feedback, and queue controls remain available

### 12.4 Git, diffs and history

The Git menu displays file status and diffs, allows selecting changes and provides repository operations such as commit/stash/reset. Commit and stash run without closing the menu, then refresh the current screen in place. Long diff lines wrap to the available width without truncation, preserving syntax highlighting and change backgrounds, with line numbers shown only on the first visual row. The source uses dedicated Git backend services, not ad hoc shell text parsing inside widgets. Patch-tool results can display structured changes with contextual source formatting; `Ctrl+O` changes replay detail without mutating files. Created-file previews and patch diffs preserve syntax context across lines, including JavaScript inside HTML `<script>` blocks. HTML patch results retain preceding source context for replay, and HTML Git diffs include full source context so isolated changes and paginated views retain embedded-language highlighting

### 12.5 Themes, localization and UI configuration

#### Theme guide

The terminal ships the signature `necli` theme as an inherited TOML resource with two variants. Its dark variant combines ink surfaces with muted mint accents, sky information, lavender keywords, warm amber warnings and rose errors. The light variant keeps the same hue families on paper surfaces with darkened, saturated accents and near-black primary text. Both variants use semantic colors shared by the interface, Markdown and syntax highlighting, background-free command completions and explicit secondary text colors rather than terminal-dependent dimming, and both are covered by the WCAG contrast test in `tests/ui/test_themes.py`

A theme is one TOML file that inherits a complete base and overlays only what it changes. Start from `extend = "builtin:base.toml"` to build an independent palette, or inherit `builtin:themes/necli.toml` to adjust the signature theme. Inheritance is recursive, tables merge, arrays and scalars replace, and the closest file wins

A theme file may define a `[dark]` section, a `[light]` section, or both. Each section holds any appearance tables, such as `[dark.colors]`, `[dark.styles]`, `[dark.syntax]` and `[dark.syntax.tokens]`, and overlays the resolved document, so child themes inherit both variants from their parent. A theme without variant sections is flat and is offered as a single variant whose polarity is detected from the WCAG luminance of `colors.bg_output`

A complete two-variant theme overrides these groups per variant:

- `colors` — semantic roles for status, text, surfaces, subagents (`subagent`), mentor panels (`mentor`), MCP (`mcp`), diff metadata (`diff_meta`) and syntax (`syntax_keyword`, `syntax_decorator`)
- `styles` — Rich text styles for plain text, inline code, secondary text, reasoning and borders
- `markdown_styles` — Rich styles for headings (`h1` through `h6`), quotes (`block_quote`), list markers (`"item.bullet"`, `"item.number"`), rules (`hr`), links (`link`, `link_url`), keyboard labels (`kbd`) and tables (`"table.border"`, `"table.header"`)
- `syntax` — code block background and current-line highlight
- `syntax.tokens` — Pygments token styles in Pygments notation

A palette-only theme can override `colors` and let the other groups follow it. Style and syntax entries can reference a role using braces, such as `"bold {accent}"`, or set their own color directly. References use the final palette after all inheritance, variant and local overrides. For example, set `[light.markdown_styles]` with `block_quote = "italic {info}"` to change only light-mode quotes. Inline code uses `styles.inline_code`, while fenced code uses `syntax`

##### Palette rules

Design light variants as their own palette, not as an inversion of the dark one. Keep these measurable roles consistent in both variants:

- Primary text must be dark on light surfaces and light on dark surfaces, with a contrast ratio of at least 12:1 against `bg_output`. The test requires at least 9:1 against every surface
- `dim_text` is secondary text, `dim_alt` is stronger secondary text and must be more contrasted than `dim_text`, and `muted` is reserved for frames and separators, so it is deliberately the least contrasted role
- Status roles, accents, comments and principal syntax tokens must reach at least 4.5:1 against their background
- Surfaces form separate steps: `bg_output` is the base, `bg_code` holds code, `bg_input` is the editor, `bg_select` is the strongest selection surface and `bg_thinking` is a distinct reasoning surface, never a copy of `bg_code`
- `bar_filled` follows `accent`, diff colors belong to the same hue family as the theme, and `onboarding_border` follows `muted`
- Give functions their own syntax color, typically `info`, so they do not merge with strings or keywords

Do not derive secondary text from terminal dimming. Pick explicit colors and check contrast with WCAG relative luminance, since perceived hue intensity is not a readability measure

##### Selecting and creating themes

Ask the agent to make a Necli theme from a style, palette, or reference. The built-in `theme-design` skill produces one TOML file with dark and light palettes. By default it inherits table styles, borders, glyphs, icons and layout, and uses the palette to express the reference. Ask explicitly to change individual interface elements. The skill includes `afterglow.toml` as a complete palette-only example. Its `REFERENCES.md` field guide compares six visual approaches, from Acme's colored work areas to Alabaster's sparse highlighting, with terminal scenes for telling similar palettes apart

For screenshot previews from a source checkout on Linux, run:

```sh
uv run python scripts/theme_preview.py path/to/theme.toml --output ./theme-previews
uv run python scripts/theme_preview.py path/to/theme.toml --output ./theme-previews --variant dark \
  --scene powershell --scene report --size 1025 842 --font 'DejaVu Sans Mono' --font-size 11 --dpi 96
```

The script renders Necli's live terminal interface in an isolated Kitty window and captures one PNG per scene and variant. The default scenes cover PowerShell file inspection, CMD commands and a failed lookup, local diagnostics, file edits and a Markdown report. Windows commands and results are fixtures: the script does not execute them, call a model or change the active theme

The PNG dimensions default to the primary X11 monitor (`xrandr`); use `--size WIDTH HEIGHT` for headless runs or other target sizes. From Kitty the script uses the current font, point size and DPI when available. Elsewhere it defaults to the system monospace font, 11 pt and 96 DPI. Use `--font`, `--font-size` and `--dpi` to target another setup. Kitty calculates the actual terminal rows and columns. Content can scroll off the top at small sizes, just as in an interactive terminal. The capture uses Kitty's own glyph rendering and fallback, not the Windows Terminal renderer

The screenshot script requires Kitty with `query_terminal` support, Xvfb, `xvfb-run`, `xauth`, `xrdb` and X11-enabled Pillow. Without `--scene`, it renders all scenes. Without `--variant`, it renders dark and light. Existing PNGs with the same theme, variant and scene names are replaced in the output directory

The Python terminal frontend ships three themes: `necli`, `moss-paper` and `observatory`. Each has dark and light variants. The default theme is `necli`. Choose a theme and variant in `/ui`, or set `extend` to its bundled path (for example, `builtin:themes/observatory.toml`) and set `variant` to `dark` or `light`. A missing `variant` key means dark

Locale assets under `resources/bundle/locales/` provide English and Russian text. Translation and formatting for interfaces live in `interfaces/shared`, while terminal-specific theme/layout logic stays under `interfaces/cli/ui`

The terminal window title includes the working directory and conversation title. By default, idle sessions have no activity prefix. Working, confirmation and completion states retain their activity indicators

`ui.toml` is the entry point for appearance. Its `extend` value is a single path, such as `builtin:themes/necli.toml` or `themes/personal.toml`, and its optional `variant` key selects `dark` or `light` for themes that offer both. Relative paths are resolved from the containing file. Parent tables are merged recursively, arrays are replaced, and the current file wins. Multiple parents are not supported. Cycles, missing parents, unknown fields and invalid values raise errors instead of silently falling back

Place custom theme files in the `themes/` directory next to `ui.toml`, normally `.data/themes/` or `$NECLI_HOME/themes/`. Each time the theme menu opens, `/ui` scans both built-in themes and user `*.toml` files. User themes appear as `themes/name`, so a user file can share a name with a built-in theme without hiding it. The theme screen has a list on the left and a live grid of read, grep, create, patch, shell, working, thinking and plan samples on the right. Samples use tool-style headers, summary markers and tool-matching output. Create and grep show three output rows, shell and thinking show five, and Working includes main/sub usage rows. Each theme is listed once with a variant icon; a swatch labels the highlighted variant using its own text and background colors. Space cycles the highlighted theme between its offered variants, and dark is listed first. Navigation updates the samples without saving. On supported terminals, only previews with the same light/dark polarity as the active theme can temporarily change the terminal canvas; this keeps surrounding text readable when previewing the opposite polarity. Narrow terminals show the list and swatch instead of the full sample grid. Enter applies the highlighted variant and Escape restores the active theme's background. Selecting a theme saves `extend` with the theme path and `variant` with the shown variant, and applies the appearance without restarting. Existing local overrides remain in effect. When the selected theme or variant changes, Necli replaces its terminal output with a freshly styled welcome panel and the recent structured chat history, using the current compact/expanded replay budget. This does not modify the saved conversation. Raw terminal output that is not part of chat history is not replayed. On supported VT terminals, including Windows consoles with VT input and output, the shell queries the original background (`OSC 11`) and cursor color (`OSC 12`) and applies `colors.bg_output` and `colors.fg_primary` respectively, only for colors that receive a valid reply within the query deadline. Normal exit, application errors and task cancellation restore the captured colors. Unsupported or nonresponsive terminals and redirected output are left unchanged. Forced process termination cannot restore terminal colors. A custom theme can start with `extend = "builtin:base.toml"` or inherit a built-in theme

The complete defaults and commented sections live in `resources/bundle/ui/base.toml`. Built-in themes inherit this base. Sections include `statusline`, `colors`, `symbols`, `menu_icons`, `menu_permission_roles`, `spacing`, `borders`, `animation`, `tools`, `tool_categories`, `terminal_styles`, `styles`, `syntax`, `limits`, `paddings`, `spinner`, `diff`, `diff_colors`, `live_stream`, `subagent`, `activity_icons` and `mascot`. Terminal styles reference semantic colors using braces, such as `"bold {accent}"`. Syntax token styles use Pygments notation. Border names use Rich box names such as `SIMPLE`, `SQUARE`, or `ROUNDED`. Unknown box and Rich spinner names are rejected. Repeated border, cursor, password and bar glyphs must occupy one terminal cell. Padding arrays accept one, two or four nonnegative entries. Menu icon overrides apply directly where menu rows are produced. ANSI emphasis uses the same `styles.strong` and `styles.secondary` settings as Rich text. `symbols.ellipsis` controls clipping markers. Preview, compact tool-summary, and subagent-summary widths, reasoning-gutter width, onboarding layout dimensions, and progress-bar width are configured under `limits`. Task-history and plan indentation are configured under `spacing`. Markdown emphasis retains its semantic formatting. Inline code in answers, reasoning and Markdown tables uses `styles.inline_code` and inherits the surrounding background unless that style explicitly sets one. Terminal reset, cursor movement and internal progress markers are protocol controls, not appearance settings. Git and patch previews share `colors.diff_add_fg`, `colors.diff_add_bg`, `colors.diff_del_fg` and `colors.diff_del_bg` for change markers and backgrounds. Underlined fragments in patch previews retain their existing text colors. Legacy `[diff_colors]` color entries no longer affect patch previews. Its prefix settings still control patch markers

A minimal local theme can change only a few roles while inheriting everything else:

```toml
extend = "builtin:themes/necli.toml"

[colors]
accent = "#ff8800"

[tools.shell]
label = "Terminal"
emoji = ">"

[limits]
max_width = 110
```

A standalone user theme typically lives at `.data/themes/ocean.toml` and defines its own surfaces and roles per variant:

```toml
extend = "builtin:base.toml"

[dark.colors]
accent = "#58c9b4"
fg_primary = "#dce5ec"
dim_text = "#92a3b0"
dim_alt = "#a6b5bf"
muted = "#425565"
bg_output = "#0b1520"
bg_code = "#122230"
bg_input = "#152633"
bg_select = "#1c3547"
bg_thinking = "#10202e"

[light.colors]
accent = "#00705e"
fg_primary = "#1c2833"
dim_text = "#52616e"
dim_alt = "#3f4f5c"
muted = "#c0cdd6"
bg_output = "#f7fafc"
bg_code = "#e9eff4"
bg_input = "#eef3f7"
bg_select = "#d9e6f0"
bg_thinking = "#e4edf2"
```

Unspecified roles come from the base. Inherited styles and syntax use the resolved palette. After saving the file, restart the terminal or submit the next message, open `/ui`, highlight `themes/ocean`, cycle variants with space and inspect the live samples before pressing Enter. Invalid TOML, unknown fields, invalid colors and invalid styles are reported instead of silently falling back. Run `uv run pytest --testmon --testmon-forceselect -m "not live" -n auto tests/ui/test_themes.py` after changing the built-in theme to check its contrast contract

Menu writes preserve comments and save only local overrides. Choosing a built-in theme changes `extend`, without clearing personal overrides. Custom themes are selected by editing `extend`. On first use, the previous `ui.json` and legacy `theme` / `theme_custom` settings are migrated when `ui.toml` does not exist. The JSON file remains unchanged as a backup and is no longer read once TOML exists. Legacy theme keys in `config.json` are no longer consulted after migration. Mascot onboarding state and subagent execution concurrency belong to general runtime settings, not theme files

These are presentation concerns and must never leak into `application/agent` or provider adapter contracts

### 12.6 Notifications and updates

Desktop completion notifications are implemented under `interfaces/cli/ui/notifications.py`. They apply to completed user-initiated turns lasting at least a minute while the terminal is unfocused. User-interrupted turns, waiting for background commands or subagents, and automatic background continuations never trigger desktop notifications. Update checks are implemented in `infrastructure/update.py` and scheduled by application lifecycle when enabled. Both are optional user-facing conveniences: failure must not turn an otherwise successful agent run into a failed model execution.

## 13. Telegram bridge

### 13.1 Overview and configuration

`interfaces/telegram/` is another frontend for the same application runtime. It does not create an independent model conversation engine. `TelegramBridge` handles bot transport; `event_mirror.py` and `presenter.py` turn events into messages; `projection.py` retains frontend display state; `callbacks.py`, `commands.py`, `keyboards.py` and the menu modules implement interactions.

Manage a shared bot pool through `/tg`. Each entry contains a display name, bot token and authorized chat ID. The live menu shows every bot, its connection state, and the owning instance ID, PID and working directory. When Telegram is enabled at startup, the instance atomically claims the first free configured bot. If none is available or the connection fails, the terminal continues without Telegram and without startup warnings in the static output or welcome metadata. Startup failures remain in diagnostics. Use the menu to retry or switch to a free bot while no task, background job or interactive answer is pending

Instances must run on the same machine and share the same runtime home (`NECLI_HOME` or the default data directory). `infrastructure/persistence/telegram_pool.py` stores the catalog in `telegram/pool.sqlite3` and holds an operating-system file lock for each reserved bot. Occupied bots are not polled by other instances. Kernel locks are released on process exit, including crashes, while stable lock files remain on disk. This is local coordination, not a distributed pool across machines

`application/telegram_pool.py` owns catalog workflows through `core/ports/telegram_pool.py`. Bootstrap supplies the adapter and instance identity. The previous `telegram_bot_token` and `telegram_chat_id` settings are imported once into the pool. The `telegram_enabled` setting remains a preference for future terminal launches. Toggling it only starts or stops the current instance, without disconnecting other running instances. Before polling on every connection, the bridge deletes the webhook with `drop_pending_updates=True`, discarding messages and callbacks accumulated while it was offline. If cleanup fails, the connection fails without polling and releases its reservation. Existing event-delivery settings, including `telegram_silent_mode`, remain unchanged

Editing and deleting entries require an unowned bot. Chat discovery also takes an exclusive reservation and never runs alongside an active polling transport. Switching reserves and checks the target before stopping the old connection. Old queues, pending interactions and frontend tasks are finished before the new transport starts. Restrict access to every authorized chat because the bridge can trigger real tool execution and, when enabled, desktop control

The bridge sends progress and final results through the event projection. User turns started from either the terminal or Telegram create a task status message when execution begins, without a separate copy of the terminal prompt. The card starts with a line showing up to 200 characters of the user task, with whitespace flattened. The message includes periodically refreshed counters: `Requests`, `Tools`, then `Tokens`. The `Tools` counter shows the total number of recorded tool calls even when the log is collapsed or limited to recent entries. The bot pins this message when it is sent, regardless of silent mode, provided Telegram permits pinning. Its counters and tool history continue updating when the agent waits for background work and resumes, and the final status is refreshed when the turn completes. The tool history uses icons instead of tool names and shows available call details. Reads and patches show the path, shell calls show the command, and searches show the pattern followed by the search path. Searches by file glob alone show the search path. Plan entries summarize the outcome, such as which steps changed status, without repeating the full plan. A new user turn starts a new status message. User submissions, on-demand status and plan, and interactive prompts still work during the task. Failed tool results retain an error marker and exit code. Patch result text reports the file update and each hunk outcome as `patch N - …`, using zero-based indices and omitting line counts. Compact terminal patch previews show only nonzero added, removed and changed line counts as `+N`, `-N` and `~N`. Telegram tool headers and task status history show nonzero line counts from structured results. Long messages and tool details may be represented through separate messages or interactive cards rather than raw terminal ANSI output. Queued and direct sends retry the current chunk before moving on after rate limits and temporary network or server errors. Temporary errors have a bounded retry budget. A failed outbound item is logged and does not stop the queue

Separate tool cards show the tool name, target and returned token count. Expand **Parameters** or **Output** to inspect the available text. Only text that exceeds the Rich Message limit is shortened. The attached JSON contains the full call and result

The pool adapter restricts access to the SQLite catalog and creates new pool directories with owner-only access. On POSIX it does not tighten an existing pool directory's permissions. Keep the runtime home and pool directory private because bot tokens are stored there

The pool adapter uses POSIX file locking on Linux and `msvcrt` file locking on Windows. Entries without a chat ID remain visible but are skipped during automatic assignment

The task journal includes intermediate assistant messages in chronological order among the numbered tool entries. While background jobs or subagents are still pending, text from `finish` and progress replies stay in the journal. Only a reply produced after that work is resolved is sent as the final answer. Divider lines identify intermediate messages without counting them as tool calls

The task card’s **Export** button downloads its session transcript as Markdown. `/export` downloads the transcript of the active session

The task card shows a separate provider line beneath the task excerpt. ChatGPT OAuth shows the remaining percentages for the five-hour and weekly windows when available. API providers show the total configured credential balance, including zero. The line refreshes with the card, and history replay preserves the values saved when the turn completed. Older cards without a recorded value omit the line

Likely parts of a long text split by a Telegram client are combined into one task. Telegram does not label those parts, so the bridge waits briefly after long fragments and checks for consecutive text messages from the same sender and thread. The bot sends and pins the usual task status preview. Ordinary short messages remain separate

In bridge and standalone modes, the authorized chat accepts documents with any extension or no extension, as well as downloadable media such as photos, video, audio files and stickers. The bot saves each file as received from Telegram under the receiving session's `attachments/` directory before queuing the turn. Photos sent as photos are passed to the agent as images alongside any caption and follow the configured image helper policy. Documents, including images sent as documents, and other downloadable media are passed as attachment markers with absolute paths rather than inline contents. The agent can open these files when needed. Telegram media groups are submitted together. The bot shows a temporary download notice while fetching attachments and configured voice notes. Download failures produce a localized notice instead of submitting an incomplete group. Telegram API limits still apply. A photo marked for a pending remote-desktop click is saved but consumed by the click interaction. Compression keeps attachment paths in a separate section when there are files to reference

In **Settings → Prompts**, send the prompt body as a message or upload a single UTF-8 `.txt` document when creating or editing a prompt. The file contents become the entire new prompt. Invalid or empty files leave the editor waiting for another reply. When editing, the bot shows the complete current prompt as a code block if it fits in one Telegram message, or sends it as a `.txt` document otherwise. Outside prompt-body input, `.txt` documents are handled as ordinary task attachments

Telegram voice notes are transcribed through Groq instead of being treated as file attachments. Set the API key in **Settings → Helpers → Transcription (Groq)** or in the terminal `/helpers` menu. The bot hides the key and attempts to delete the message that supplied it. Enter `off` to clear it. The bot downloads the voice note into memory and sends it to `whisper-large-v3-turbo` using the global proxy when configured. The transcript follows the caption and is queued as user text, not a command or settings answer. Missing configuration, download or transcription failures, and empty transcripts are reported without submitting a task

For outgoing attachments, the `telegram_send` tool is available whenever the bot is connected, whether the request comes from the terminal or the chat. It is not exposed without a connected bot or in headless runs. It accepts `files` as a list of objects containing `path` and optional `as` (`document` by default, or `photo` for an inline image). Relative paths are resolved from the turn's working directory, and absolute paths can point to any readable regular file. No tool approval is requested. Attachments go directly to the authorized chat, even in silent mode. By default, consecutive photos are sent in albums of up to ten and documents are sent separately, in input order. The optional `rich_text` field embeds the first successful upload batch in a formatted report, or sends the report and files separately when the rich payload is rejected. Each successful upload returns its Telegram message ID. A local file error does not prevent other files from being sent. If Telegram rejects an album, all photos in that album are reported as failed

Waiting messages, including file submissions, receive a best-effort bot reply with an inline Cancel button. A failure to send the notice or remove its button does not discard the task. Cancellation removes the selected message by its source ID, including from the middle of the queue, without reordering the remaining inputs. The bot removes the button and replies to the original input to confirm cancellation. The button also disappears when execution starts, and stale or repeated callbacks cannot cancel active work. Queue controls bypass silent-mode buffering

The standalone bot and terminal bridge use Rich Messages for menus, service notices, replies, tools and attachments. Inline keyboards stay attached to their messages. The bot uses standard Telegram delivery when the Bot API rejects Rich Messages. Final replies and replayed answers support native headings, nested lists, tables, LaTeX, citations, collapsible sections and embedded media. Rich text is split at document block boundaries rather than the standard message limit. The renderer budgets UTF-8 bytes conservatively so the Bot API cannot silently shorten long Unicode pages. If a single block cannot fit or a split would separate references from their targets, the original answer is also delivered as a Markdown file. Artifacts sent explicitly through `telegram_send` may include an optional `rich_text` report, with the verified files embedded after the report. The regular file delivery path remains available. Incoming rich articles and their attachments are submitted as task content, not commands

The standalone bot and terminal bridge send the final reply as a new message in every mode so Telegram can notify you of completion. The pinned task card shows progress and the tool log, not the reply. This applies to both Rich Messages and standard messages:

- **Silent mode → Answer only:** Tool results stay in the card's log. The bot sends the reply when the task ends. If you interrupt the request, the bot sends the partial reply separately
- **Silent mode → Tools:** At the end, the bot sends buffered tool results in completion order, then the reply
- **Silent mode off:** The bot sends tool results as they are ready. Live reply previews can use a temporary Telegram draft or a standard message outside the card

The task card shows the current action above the journal: research, work, testing, waiting for background work, or writing the final answer. A blank line separates the counters from the action and journal. Rich cards also leave a blank line before the Export and Stop buttons. The action label disappears when the turn ends. The `telegram_show_thinking` preference controls standalone draft labels and reasoning in standard messages. The pinned task card uses buttons for the plan, workers, processes, and the tool log. The Show and Hide buttons preserve the log's state across live edits. Rich cards show up to 100 recent calls when the log is visible, while standard messages show up to 20. Long journal entries can reduce how many fit, without removing the current action or the error footer. The `telegram_send` entry shows `📩` followed by the requested file paths in order. The bot uses the selected interface language for action phrases, counters, tool controls and service messages

### 13.2 Telegram commands and menus

In the configured private chat, use `!` in either terminal bridge or standalone mode. If the entire input after `!` names an existing regular file, such as `!reports/weekly report.pdf` or `!/tmp/report.pdf`, the bot sends that file as a document rather than executing it. Relative paths start in the current workspace. Spaces in paths are supported with or without surrounding quotes. Other input, such as `!pwd`, runs as a shell command in the current workspace. Commands must fit in one message and run immediately outside the agent queue, without adding anything to the model conversation. The bot returns the exit code and the full stdout and stderr, even in silent mode. Output that does not fit in the message is sent as a UTF-8 text file, subject to Telegram's upload limit. Only use a chat you control: these commands run with the Necli process's permissions, outside the model's tool permissions.

The Telegram command menu lists only `/start`, `/help`, and `/export`. The bot also accepts the other commands below when typed manually:

| Telegram command | Action |
|---|---|
| `/start` | Show active model and initial controls |
| `/help` | Explain how to submit tasks and restore the session controls |
| `/new` | Start a new conversation |
| `/status` | Show whether the agent is idle, working or waiting for a background task, regardless of silent mode. Show the provider balance or remaining subscription percentages and reset times, context usage, and runtime details. List session and round requests, tool calls, cached input, uncached input, output, and estimated spending in separate sections. Each section shows subagent tokens and estimated spending separately from the main agent. Select the inline Refresh button to update the same message |
| `/plan` | Display active plan |
| `/export` | Send the current session history as a Markdown (`.md`) document, including tool activity and usage totals, or report that the session is empty |
| `/stop` | Request a soft stop during an active turn. Interrupt cancels the active turn or its delegated workflow and prevents automatic resumption |
| `/compress` | Ask for inline confirmation. Confirming replaces the prompt and buttons with the initial compression status. Cancelling deletes the prompt |
| `/settings`, `/menu` | Open settings with a guide to each section and how to use it |
| `/mode` | Select agent/planning/swarm mode |
| `/silent` | Toggle buffered delivery |

For a selected router, `/status` and the task card use the route that last served it in the current chat if that route still belongs to the router. If there is no such route, both views show limits for the first enabled, authenticated subscription account in route order. If the selected route uses an API provider or no eligible subscription account is available, both views show the configured balance of the router's distinct child providers. `/status` includes reset countdowns when available and refreshes subscription data in the background. Use the inline Refresh button to read the latest values

The bot announces agent startup and graceful shutdown in the configured language, even in silent mode. The settings overview explains each section in its own paragraph. Each section includes practical next steps, such as selecting a model, setting a standing instruction under Role, or choosing what the bot sends in Silent mode. The guidance is available in English and Russian

Telegram reply and inline menu buttons use leading action-specific emoji in both languages, including dynamic model, provider, credential and prompt entries. Text on buttons starts with a capital letter. Reply-button labels match regardless of case. Without private topics, the main controls are on the reply keyboard. With private topics, send `/menu` inside the topic to get buttons attached to the bot's message. The buttons act in that topic without sending a new user message. Settings → Silent mode explains the feature, shows its current state, and lets you turn it on or off or choose Tools or Answer only. Both preferences are saved. The `/silent` command toggles the mode without changing the delivery choice. The reply keyboard and callback menus also expose model selection, providers, routers, subagents and permission/poll interactions. Removing routers, provider models or credentials requires confirmation and can be cancelled. The main model picker shows models pinned in the terminal first, without duplicating them. Old model-picker buttons expire when a new picker opens. Back from a router model picker returns to its routes, and provider-model actions return to their list page. Invalid numeric inputs can be corrected without discarding valid model-form fields. These calls act through `FrontendServices` rather than reaching directly into provider internals. The terminal UI and Telegram UI may display the same work differently while keeping one underlying session state.

Status, plan, and interactive settings replies do not wait for queued agent output. Settings navigation remains available while an operation is running, and repeated clicks on that operation do not start it again. Provider and generation settings are read by subsequent model requests without reopening the current conversation. The bot applies and acknowledges a model selection immediately, including during an active turn or while a workflow runs in the background

After you enter a filter or save a setting through chat input, the bot sends the result as a new message at the bottom of the chat. Browsing with inline buttons updates the message containing those buttons

When you edit a saved role under **Settings → Role**, the bot sends its complete current text in copyable code blocks before asking for the replacement. Long roles are split across messages without truncation

In a provider’s credential menu, **Show key** replaces the menu with the full, copyable API key. **Back** restores the masked credential menu in the same message

**Settings → Providers** lists two providers per row, including separate ChatGPT OAuth accounts connected through the terminal's `/api` menu. Open an account to see its sign-in status and models, activate it, or set its **Account proxy**. Send `off` to use the global proxy setting again. Use the terminal for proxy URLs with credentials to avoid posting them in chat. Sign in or disconnect through the terminal

To create an API provider from **Settings → Providers → Add**, enter its name, pick the API format with an inline button (OpenAI above Anthropic), and enter its URL and API key. The terminal and Telegram generate an unused provider ID from the name. For OpenAI-compatible providers, enter a base URL such as `https://example.com/v1` or paste the full `https://example.com/v1/chat/completions` endpoint. For Anthropic, enter the base URL without `/v1/messages`. Skip the key for endpoints that do not require authentication. Back returns to the previous step. After saving, the bot sends the updated provider list as a new message and requests the new provider’s model catalog in the background. It adds any discovered models to the model list without sending a success or error message to the chat

The inline Settings menu uses the same saved configuration as the terminal. Parameters includes independent GPT Pro and Fast switches. Helpers sets the helper and image model routes, image mode, and per-action routing. Compression changes the automatic context pruning switch, feature scopes and thresholds. Tools changes availability and Permissions manages individual and bulk decisions. Skills accepts user instructions directly in chat. Plugins supports installation, marketplace browsing, enablement, updates, removal and running instructions. MCP and LSP manage configured servers, including adding stdio MCP servers, toggling or removing servers, and configuring automatic LSP diagnostics. The Subagents button sits below the MCP and LSP buttons. The Subagents menu accepts user instructions directly in chat. These menus are available in both bridge and standalone modes

The Sessions button in the main controls opens the paginated workspace catalog. Use `/start` in an ordinary chat or `/menu` inside a private topic to show the controls. Use the top row to filter by a title fragment or local last activity date (`YYYY-MM-DD`). Filters can be combined and cleared. Selecting a session shows its last activity, task count, cumulative tokens and estimated cost, with actions to pin, unpin or continue it. Pinned sessions appear first and share the same pins as the terminal catalog. Without private topics, Continue queues the switch without interrupting a running turn and restores up to five recent completed tasks. Each restored card is followed by the reply as a separate message. In **Silent mode → Answer only**, tool results stay in the card's log. In the other modes, separate tool results appear in completion order between the card and the reply. The cards, tool results and replies use Rich Messages unless the Bot API requires standard formatting. Replayed cards show the task excerpt, request and token counters, and numbered tool summaries. Rich cards keep the tool log expandable. The final preview is saved alongside the session. When no snapshot exists, the preview is reconstructed from archived messages and tool results without running the tools again. Saved replies use the same formatter and limits as new replies. Without private topics, the bridge switches the terminal to the same session and replays recent history without asking for terminal input

### 13.3 Interactive polls and background work

For tasks submitted from Telegram, `poll` and tool permissions configured to ask use inline buttons in the chat, including in silent mode. The same applies to automatic continuations of that task. Tasks submitted from the terminal keep their terminal interactions. Configured allow and deny rules still apply, and a missing Telegram approval denies the tool call. Running workflows, subagents and background shell commands add buttons to their originating task preview in every delivery mode, including Silent → Answer only. Buttons show `🤖` followed by the task or workflow name, or `⏳` followed by the shell command. The preview shows one entry per row and up to three entries per page, with paging controls below. Opening an entry, receiving progress and closing an entry all update the same message. The first button in every detail view returns to the task preview. A standalone subagent shows requests, tokens, numbered tool calls and its latest response. A workflow shows run totals, phase statistics and a paginated worker list with up to twelve numbered buttons per page, four per row. Select a worker for its details or choose Overview to return to the workflow summary. A background command shows its status and live output. When an entry finishes, its button disappears from the task preview. If its details are open, the same message shows the final status and output until you choose Back to task preview, even if the parent task has already finished. A completed tool result is a runtime notification, not an instruction authored by the Telegram user.

### 13.4 Standalone Telegram mode

The terminal bridge and standalone bot use the saved `/proxy` setting for Telegram Bot API requests, including polling, file transfers, connection tests, and chat discovery. When the proxy is changed or cleared, a running bridge or standalone bot reconnects automatically without discarding queued Telegram messages or restarting the agent session

`necli tg [--workdir PATH]` starts one live agent session using the saved active provider and model. The workspace defaults to the current directory. The command claims a free bot from the same pool as `/tg`, regardless of the terminal's `telegram_enabled` preference. If you run it under a service manager, use the same `NECLI_HOME` and account that own the configured provider and bot pool. A busy or empty pool is a startup error

The service does not open a TTY, desktop connection, or HTTP listener. It polls Telegram and uses the existing bot for text, photo, and file input, streaming responses, tool approvals, polls, and background work. History is saved to the shared session store. Without private topics, each process starts a new conversation and can reopen a saved one using the Sessions button. `SIGINT` and `SIGTERM` stop polling and release the bot reservation

Enable Threaded Mode in @BotFather for native private topics in both the terminal bridge and standalone mode. Sidebar Mode puts the topic list in the chat's sidebar. Send `/menu` inside the topic you want to control. If an old reply keyboard is still visible in All, send `/start` there to remove it. New chat creates a topic and Sessions → Open in topic links a saved conversation to a topic. A topic created directly in Telegram also starts with an empty conversation. When a terminal prompt runs in a session without a Telegram binding, the bridge creates a topic using the session title and sends the task there. Later prompts reuse that binding. Tasks run one at a time across topics. Sending a task restores its history without replaying it in Telegram. In bridge mode the terminal switches to that session when its task reaches the queue. The main chat has its own history. Settings remain shared. Bindings persist per bot, chat and workspace in the pool database. Explicit topic names are preserved

Use Sessions → Delete topic and session and confirm while idle to remove both the Telegram thread and local history including attachments. Telegram does not send bots a topic deletion event for manual removal in the client, so deleting directly in Telegram keeps local history. Closing a topic does not delete anything

### 13.5 Remote desktop controls

`interfaces/telegram/remote_control.py` implements optional desktop control using the `core/ports/desktop.py` contract and a concrete desktop adapter (`infrastructure/desktop.py`). The adapter selects the Win32 backend on Windows and the XTest backend elsewhere, which requires a compatible X11 display. Opening desktop control shows the current screen. Refreshes and desktop actions update the same screenshot message. The bot deletes desktop-control commands, marked photos it consumes, and text submitted for desktop typing when Telegram permits deletion. The `lmb 2` button sits to the left of `input` and uses the same marked-screenshot flow as a single click, sending two left clicks 500 ms apart before updating the screenshot. It is not a generic remote-desktop implementation for arbitrary Wayland/headless hosts. Bot credentials and authorized chat configuration are critical security boundaries for this feature.

## 14. MCP and LSP

### 14.1 MCP servers

`infrastructure/tools/mcp_client.py:MCPManager` manages server processes/connections, lists available remote tools, invokes them and releases sessions. Configuration comes from the runtime `mcp_servers.json`. `/mcp` uses the compact `/mentor` frame, with Enter toggling a server directly and Space marking servers for the bottom **Delete selected** action. One divider separates server rows from the shared addition/deletion section without extra blank lines. There is no reconnect-all button. Round icons indicate enabled/disabled state without on/off text or square checkboxes. All row labels share the same indentation, and a right-aligned checkmark identifies servers selected for deletion. Deletion requires confirmation, and server rows do not open nested menus. `register_mcp_tools` projects discovered tools into the existing `ToolRegistry` with names of the form `mcp__server__tool`, and disconnection/reconnection changes the available catalog

In the terminal `/mcp` menu or Telegram settings, choose **stdio** for a local command with optional arguments and environment variables, or **HTTP** for a Streamable HTTP endpoint with optional headers entered as a JSON object. Existing configurations without `transport` use stdio. An HTTP entry in `mcp_servers.json` looks like this:

```json
{
  "servers": [
    {
      "id": "memory",
      "transport": "http",
      "url": "http://127.0.0.1:8888/mcp/default/",
      "enabled": true
    }
  ]
}
```

For endpoints that require authentication, add `"headers": {"Authorization": "Bearer YOUR_TOKEN"}` to the entry. Headers are stored in the runtime configuration file

MCP server availability is external. A configured server may not start, its tools may disappear, and its advertised schema is not proof that executing it is harmless. Permission and tool-availability policies still apply. To diagnose server failures, inspect the configured executable and environment or HTTP endpoint and authentication, along with server logs and `/mcp` integration status rather than changing the agent loop.

The main agent can use MCP in the terminal, Telegram, `run`, and `serve`. Headless invocations open configured integrations for the duration of the request and close them afterward. With one server offering eligible tools, the main agent receives those tools directly. With multiple eligible servers, it initially receives only `mcp_search` alongside the built-in tools. Its description lists server IDs and, when advertised by the server, brief descriptions. It does not expose server commands, process arguments, or instructions. Disconnected servers and servers without eligible tools do not count toward the threshold

`mcp_search` searches locally by exact tool name or short English keywords, with an optional exact `server` ID filter. Exact names come first, and keywords in names rank above keywords found only in descriptions. Up to five results are exposed as native tools on the next model request and stay available for the current turn while still eligible. Searching does not call any server. Hidden tools cannot be invoked before discovery, and all remote calls still require normal validation and permissions

### 14.2 Language Server Protocol

`infrastructure/tools/lsp_client.py:LSPManager` configures language servers and supports internal diagnostics through LSP JSON-RPC requests. No built-in LSP tool is exposed to the model. Language servers are configured under `lsp_servers.json` and associated menu settings and must be installed or otherwise executable on the host. `/lsp` uses the same compact frame and direct Enter toggle as `/mcp`. Space marks servers for confirmed batch deletion using the bottom **Delete selected** action. One divider separates server rows from a shared section containing auto-diagnostics, stop-all, and deletion. Round icons indicate server and auto-diagnostics state without on/off text or square checkboxes. All row labels share the same indentation. A right-aligned checkmark identifies servers selected for deletion, and section dividers have no extra blank lines

The LSP manager locates project roots, maps file paths to URIs, opens documents and returns diagnostics. It does not supersede unit tests, static code analysis, or architecture tests. Use `grep` and `read` for source navigation

## 15. Native document engines

### 15.1 Word: DOCX

`infrastructure/documents/docx/` contains local OOXML parsing, document generation and targeted editing. The `docx` tool delegates to `infrastructure/tools/files/docx_tool.py`. Its public actions are `create`, `edit`, `inspect`, and `export_json`

The parser represents document content as paragraphs/runs, tables and structured blocks; the generator can create formatted text, sections, charts, notes and other document elements. LaTeX-to-Word math conversion lives in `mathml.py`; the editor can target existing content rather than blindly rewriting a complete Office package. A malformed or unsupported command is an error, not a reason to silently produce invalid XML.

Table blocks accept `cellMargins` for default padding on the top, left, bottom, and right and `cellSpacing` for the gap between cells. A cell can override any side with `margins`. Use a cell or paragraph `format` to set text spacing and indents. Physical distances are measured in twips (20 twips = 1 point), and `lineSpacing` is a line-height multiplier. Use `set.table` to change layout or edit selected cells without rebuilding the table. `cells[].text` replaces plain text in a uniformly formatted paragraph while keeping its formatting. `cells[].paras` replaces the selected cell's paragraphs and supports formatted runs. Cell coordinates are zero-based and follow the inspected rows, not the underlying grid columns

Tables support section-relative or explicit width, fixed layout or AutoFit, native Word table styles, per-edge borders, conditional style regions, repeating multi-row headers and row pagination properties. `set.table` can style rows and columns or reshape regular grids without replacing neighboring cells. Grid operations use grid coordinates, while targeted cell edits use the cell positions returned by `inspect`

Charts are native editable Word charts with an embedded XLSX workbook. In addition to line, bar, pie and area charts, the generator supports doughnut, numeric XY scatter and combined bar/line charts with a secondary value axis. Chart appearance includes legend, labels, axes, series and point colors, markers and line width. `set.chart` patches supported appearance and data in place. Data edits require workbook-backed references and update both the caches and workbook without replacing the drawing. Use `null` for intentional gaps and provide matching lengths for each pair of data arrays

The model receives a compact schema for the call envelope. Every action requires `path`, and `edit` also requires `ops`. The envelope and detailed chart and table constraints are enforced locally before document access. See the bundled `docx-mastery` skill for nested syntax, examples, and authoring guidance

### 15.2 PowerPoint: PPTX

The `pptx` tool supports `create`, `edit`, `inspect`, `render`, `validate`, and `export_json`. `read` gives a paginated outline of slides, names, hidden-slide markers, editable element IDs, and text previews. Deck inspection lists available layout IDs and names. Slide inspection includes `name`, `hidden`, `transition`, `layout`, and `speakerNotes` and resolves drawing hyperlinks. Successful create and edit calls return operation results with the IDs of newly created elements. The model receives a compact schema for the call envelope. Nested operation arguments are validated locally before document access. The bundled `pptx-mastery` skill supports planning, teaching, reporting, presenting research, making decisions, storytelling and reviewing existing decks. Its short entry point routes each task to references in the skill directory. New designs start with the audience's prior knowledge and the viewing format. The agent previews the opening, hardest explanation and payoff together before expanding the deck. Targeted edits follow `editing.md` and preserve unrelated content and design. Read `operations.md` for syntax or `layouts.md` for editable JSON examples, including a three-slide visual lesson. The editorial recipe takes a local portrait photo

Slides are zero-indexed and element IDs are scoped to one slide. An edit can target the current file or publish a copy through `out`. A rejected batch leaves the destination unchanged. The engine only rewrites affected slide XML and package parts. New slide objects have a visible default size. Pass explicit coordinates and extents when placement or aspect ratio matters. Top-level drawings can be aligned and distributed by their unrotated frames relative to the selection or the slide. Native straight connectors can bind to shape sites. Previews draw the stored connector frame without rerouting. Native tables support inserting and deleting rows and columns, merging and splitting cells, and individual cell text, font, and fill edits. Native column, horizontal bar, line, area, pie, and doughnut charts contain editable embedded workbooks. Set RGB series or slice colors, the legend, and value labels when creating a chart. Use `set_chart_data` to replace supported chart values and labels without replacing the drawing. Speaker notes are laid out on printable notes pages and can be copied when duplicating a slide. Slides can be named and given transitions. Drawings can carry alternative text. `validate` checks package integrity and minimum theme style lists, not complete Office conformance

Literal replacement can match text split across formatting runs within one paragraph, including table cells. Inserted text uses the formatting of the first matching run. PNG and SVG previews resolve supported background styles from the slide, layout, master and theme, including repeating embedded bitmap backgrounds. Visible decorative drawings from layouts and masters are rendered behind the slide's own objects and do not become editable slide elements. Previews are approximate. Verify desktop layout and unsupported Office features in an editor before distributing a presentation. To export all visible slides to PDF, call `render` with `format: "pdf"` and an `out` path. This requires LibreOffice on `PATH` and leaves the source presentation unchanged

### 15.3 JSON creation and export

For either tool, `{"action":"create","path":"output.docx","jsonPath":"recipe.json"}` creates a document from a UTF-8 JSON file. The Word recipe accepts `blocks`, `options`, and `eastAsiaFont`. The PowerPoint recipe accepts `ops` and `size`. Do not mix `jsonPath` with inline creation content. Relative recipe image paths resolve from the JSON file's directory. All recipe images must stay inside that directory tree. The tool assesses both the document and JSON paths under the configured filesystem policy

`{"action":"export_json","path":"output.docx"}` writes `output.json` next to its source. It works the same way for `.pptx` and leaves the source unchanged. An existing JSON file is replaced only with `overwrite:true`. The export is a package snapshot with `format` and `parts` rather than an authoring recipe or a render tree. It stores XML parts as text when UTF-8 and other parts as base64, including media and workbooks. Use the exported JSON as `jsonPath` to restore the original package contents. ZIP container metadata and compression can differ from the original. Package JSON import and export are limited to 10,000 parts and 256 MiB of uncompressed package data

### 15.4 Reading PDFs, spreadsheets and images

The generic `read` tool supports additional formats for inspection, including PDF, image files, tables and spreadsheets. SVG files are read as source text with the usual line offset and limit, without rendering or validating the markup. Raster images are returned as image attachments. The exact parsers live under the file tools and their declared dependencies. These input readers do not imply that the application has a complete general-purpose PDF or spreadsheet editor. Use the native DOCX tool to edit Word documents.

## 16. Additional workflows

### 16.1 Mentor review and repair

`/mentor` activates a separate model-assisted review workflow implemented under `interfaces/cli/commands/mentor*`, `bootstrap/mentor.py` and `resources/prompts/mentor.py`. It is distinct from the `verify` subagent role: mentor mode can review completed tasks, report defects, and drive repair rounds within the configured maximum (`mentor_max_rounds`, default ten). Disable it if per-task review overhead is not wanted.

The `/mentor`, `/proxy`, and `/params` menus share a compact themed frame, highlighted selection, uniformly styled light neutral right-aligned values, and keyboard hints. The first screens of `/tg`, `/insights`, `/prompts`, `/helpers`, `/lsp`, `/mcp`, `/lang`, `/ui`, `/agents`, and `/autoprune` use the same frame and neutral value styling while retaining their search, scrolling, actions, and nested editors. Panel widths follow their content up to the terminal width rather than a fixed cap. Compact menu items show consecutive label-and-value rows without per-item explanation lines. Hidden explanations remain searchable and do not affect panel width. Long names and values wrap within the panel instead of being truncated. Parameter editing and reasoning-effort selection return to the parent panel on Esc without saving

The `/mentor` panel toggles automatic review with Enter and shows the selected model on a separate row. Selecting that row opens the searchable model catalog without changing the main model or automatically enabling review. Choose a mentor model before using automatic review. The panel also shows the round limit, opens persistent instructions on a separate input screen, and separates the destructive task reset action. Esc in the instruction input returns to the panel without saving. Use the arrow keys to navigate, Enter to select, and Esc to close

Mentor review is a model judgment, not proof of code correctness. It does not replace explicit test execution and review of the final diff.

### 16.2 Cross-session insights

`application/insights/service.py:generate_insights` reads persisted sessions through the injected session service, computes local metrics and a bounded transcript, sends a structured analysis request, and renders a standalone HTML dashboard. The report includes UTC daily activity with period and metric filters, CSV export, session distributions and statistics, directory and exact model-name breakdowns, token accounting coverage, dark/light themes, and print/PDF support. Filters affect only daily activity. Missing metadata is shown as unavailable with coverage counts, not silently replaced by zero. Branch archives are not deduplicated. Git commits, verified billing and task success are not collected. Model-generated analysis remains in a separate expandable section. Rendering belongs to `interfaces/shared/insights`; persistence uses `infrastructure/persistence/insights_report.py`. `/insights` starts the workflow, and saved report management is available through the same `/insights` menu

Reports summarize local historical sessions and can include statistics, usage patterns and model-generated interpretation. Their interpretations should not be confused with measured repository test results.

### 16.3 One-off helper actions

`/poke` sends a separate question outside the main conversation context as configured. It can execute up to five calls to read, grep, shell, web_search, or web_fetch in one tool round before answering. Tool activity is not displayed, and normal tool permissions apply. While waiting, the mascot displays scheduled retry counts and error names alongside its animated phrase. `/reflect` analyzes session behavior and can suggest new project instructions. Helper/main route selection is managed centrally in `application/model_routes.py`; each command should use that route resolution instead of hardcoding a provider.

### 16.4 Onboarding and update checks

Onboarding collects the language and theme before entering the interactive shell. Highlighting a theme previews its background. On supported terminals, the entire canvas follows the preview after the terminal reports its original background, which is restored when the picker closes. Cancelling exits startup without completing onboarding. Startup provisions a default provider when none is configured, and authentication is configured in `/api`. Background update checks compare a Git-based development checkout to the configured remote when enabled. They belong to startup/lifecycle and infrastructure adapters, not to every new agent turn.

## 17. Logging, diagnostics, and troubleshooting

### 17.1 Structured logging

`infrastructure/configuration/logger.py` wraps Loguru and tags events with a contextual session, turn, round, request, subagent and tool-call identity. `infrastructure/observability/` supplies event telemetry and sinks. Logs are separate from the user's conversation history.

Logs are stored under a complete source checkout's `logs/`, or under the appropriate runtime home for installed layouts. Set `NECLI_LOG_DIR` to override this root directory. Each process writes to its own `YYYY-MM-DD_HH-MM-SS_process-<pid>-<random>/` subdirectory. Names sort by the local date and time when logging was initialized. Concurrent runs never share active files, rotation archives or temporary archive files. A log and its parent directories are created only when the first matching record is written. Each log rotates at 1 MB and retains its three latest rotations in one ZIP archive. A single oversized record is kept intact. Existing logs at the root are left untouched. Debug/console verbosity can be controlled by the documented Loguru-related environment switches (`NECLI_DEBUG`, `NECLI_LOG_DEBUG`, `NECLI_LOG_CONSOLE`). When debugging, inspect a small relevant tail and avoid pasting API keys, OAuth tokens or raw sensitive tool inputs into issue reports

### 17.2 Common failure points

| Symptom | First place to inspect |
|---|---|
| No model configured | `/api`, `/models`, runtime `apis.json`, OAuth status |
| Provider timeouts | Model endpoint, configured proxy, stream idle timeout, provider retry logs |
| Unexpected tool block | Current mode, disabled tools, per-tool permission scope, hook result |
| Missing MCP tool | MCP server status and dynamic registration, not the static tool list alone |
| Missing LSP diagnostics | LSP server availability, project root, file language |
| Subagents modify the same file | Shared workspace (`isolate=false`) and overlapping task ownership |
| Isolated subagent changes missing from main tree | Integration is published on a separate branch and does not update the user checkout. Inspect the integration report and branch before merging |
| Saved session not found | Effective `NECLI_HOME`, session ID and current data-root selection |
| UI shows stale code | Restart the running application after source changes |
| Test collection fails | Missing full repository manifests/dependencies or unavailable optional process tools |

### 17.3 Startup and shutdown

The terminal welcome panel uses the selected theme's semantic colors and configured border, styles, and spacing. Its title displays the installed package version. The left column contains the block-letter logo, model/provider, workspace, and integration status. The right column contains keyboard tips, including Ctrl+D to exit. The divider spans both columns' content height. Column widths follow their longest lines, with five spaces before the divider and two spaces before the right frame edge. The panel does not expand to fill the terminal. Narrow terminals stack the columns

`bootstrap/lifecycle.py:ApplicationLifecycle` initializes runtime paths and integrations, schedules optional maintenance (data cleanup, update checks and usage refresh), and owns cleanup of those tasks, integrations and the runtime. Do not add background threads or provider sessions without attaching their lifetime to an existing owner. If startup is abnormally slow, isolate whether it is imports, provider discovery, integrations, terminal initialization or process spawning; the `cli --help` path deliberately avoids eager runtime composition.

## 18. Development, architecture checks, and tests

### 18.1 Test classification

The test suite uses one semantic group per test plus an independent `slow` flag. `tests/conftest.py` classifies tests with help from `tests/markers.py`. A `live` test is external-service-dependent and must not run during ordinary local validation.

| Marker | Meaning | Recommended timing |
|---|---|---|
| `unit` | Isolated functions, classes and mocks | After routine edits |
| `architecture` | Dependency graph, imports, layer ownership and contracts | After moving/changing modules |
| `integration` | Collaborating modules, frontends and subprocess behavior | After feature changes |
| `slow` | Independent tag for costly E2E, PTY or process tests | Before merging/releasing |
| `live` | Real external APIs and potentially billable calls | Manually, with explicit credentials |

### 18.2 Typical commands

Run these from the full repository root after syncing dev dependencies:

```bash
uv sync --extra dev

uv run ruff check src tests --no-cache
uv run ruff format --check src tests
```

During development, use testmon to select tests based on changes. Add test paths for focused checks:

```bash
uv run pytest --testmon --testmon-forceselect -m "not live" -n auto
```

Before a release, disable testmon and run the full non-live suite:

```bash
uv run pytest --no-testmon -m "not live" -n auto
```

Run live tests only as an explicit opt-in:

```bash
NECLI_LIVE_TESTS=1 NECLI_API_KEY=... uv run pytest --no-testmon -q -m live
```

Live tests may require additional dedicated feature flags and an isolated environment. They can access external services, incur costs and, for tool-enabled tests, execute commands. Never put a real key in tracked scripts or documentation. `-m` overrides the default marker expression from the full repository pytest configuration; explicitly exclude `live` in broad local runs.

### 18.3 Safe test environment

`tests/conftest.py` creates a per-run sandbox in the system temporary directory unless a repository-local `--basetemp` is specified. It overrides `NECLI_HOME`, `NECLI_LOG_DIR` and child-process `PYTHONPATH` so tests use the current source tree rather than a stale installed version, and removes the sandbox when complete. Never point destructive test commands at real user state.

### 18.4 Architecture checks

Use the layer boundaries in `AGENTS.md` and the dependency matrix in section 2 for code review. The previous static import-graph test and module inventory are retired. Run focused runtime composition, ownership and integration tests when dependencies or workflows change. Those tests verify executed behavior but do not prove every architectural import boundary.

### 18.5 What must be reviewed before finishing a change

1. Inspect the exact source diff and make sure unrelated files and generated runtime artifacts were not altered
2. Confirm the change has a clear owner and follows the permitted import matrix
3. Run the relevant unit, architecture and integration test subsets
4. For public behavior changes, update `/help`/command metadata, `README.md`, `DOCS.md` and `AGENTS.md` only where their claims changed
5. Run `uv run pytest --no-testmon -m "slow and not live" -n auto` before a significant release and live tests only with deliberate approval

## 19. Extension recipes and contributor guidance

### 19.1 Implement a tool

Start from a tool with similar semantics under `infrastructure/tools`. Define a `RegisteredTool` with a canonical descriptor and JSON Schema, a permission assessor, an execution handler, mode/role policy and error behavior. Add that registration to `_BUILTINS` in `bootstrap/tool_registry.py`. Avoid creating an alternative registry, schema cache or direct model-call-specific dispatch route. Test schema normalization, mode filtering, permissions, result delivery and session recording.

### 19.2 Implement a provider

Implement the transport in `infrastructure/providers` and wire its factory/discovery/authentication/usage through the provider plugin registry assembled in `bootstrap/providers.py`. Normalize input/output using existing domain-facing models, and keep network retries and protocol errors inside the provider adapter. Test streaming termination, native tool calls, cancellation, credentials, usage accounting and router interaction. Never make the application engine import the concrete provider.

### 19.3 Implement a slash command or setting

Add the command to `interfaces/cli/commands/definitions/catalog.py` and bind it through the command definition/dispatch layer. If it changes a shared workflow, implement that workflow in `application` and expose it through frontend service contracts; composition supplies implementations. Keep terminal input/overlays inside the CLI frontend and Telegram-specific behavior inside the Telegram frontend. Add translation keys and tests for the affected UI path.

### 19.4 Add a repository-backed feature

Place shared data shapes in `core/models`, an abstract persistence interface in `core/ports` if needed, orchestration in `application`, and actual filesystem/API access in `infrastructure`. Wire ownership in `bootstrap`. Keep mutable state in its owning run/session/service rather than hiding it in a module global. Check cleanup, cancellation, restoration and concurrent access before calling the feature complete.

### 19.5 Change subagent execution

Preserve `ModelToolLoop` as the common execution owner, `SubagentScheduler` as the DAG authority and the workspace provisioner as the only source of isolated working-directory state. Check main/helper route resolution, context isolation, dependency forwarding, role policies, cancellation, result persistence and integration with background notifications. Concurrent tasks using the shared workspace must not silently receive write access to the same files.

## 20. Boundaries and known limitations

- Installed dependencies and optional external tools must match the current repository manifests and host environment
- Worktree isolation requires a functional Git environment. Automatic integration and review operate on a separate branch. Successful publication advances the handoff ref, not the parent working tree or HEAD
- Prompts guide behavior. Tool availability, permissions, workspace restrictions and role-specific runtime checks enforce constraints. Tests verify those mechanisms rather than enforcing them at runtime
- Provider-reported usage, model discovery and configured prices depend on external services and are not guaranteed to stay current
- MCP/LSP behavior depends on independently configured and available external servers
- Telegram remote desktop depends on host desktop capabilities and authorized bot access
- DOCX parser support does not guarantee pixel-identical behavior in every external Office application
- Routine test commands intentionally exclude live tests

## 21. Reference index

| Goal | Inspect first |
|---|---|
| Dependency boundaries and module ownership | `AGENTS.md`, section 2.2 of this document |
| Agent loop and turn lifecycle | `application/agent/loop_kernel.py`, `engine.py`, `runner.py` |
| Streaming/native tool calls | `application/agent/stream.py`, `native_tool_stream.py` |
| Provider setup and authentication | `bootstrap/providers.py`, `infrastructure/providers/` |
| Shared tool catalog and validation | `bootstrap/tool_registry.py`, `infrastructure/tools/catalog.py`, `runtime/arg_validation.py` |
| Subagent DAG, roles, models and workspaces | `application/agent/subagent_api.py`, `subagents/`, `infrastructure/tools/subagent.py` |
| Settings and runtime data paths | `infrastructure/persistence/settings_store.py`, `infrastructure/configuration/paths.py` |
| Session storage and context pruning | `application/sessions/`, `infrastructure/persistence/sessions.py`, `application/context_pruner.py` |
| Skills and presets | `infrastructure/skills/`, `infrastructure/presets/` |
| Terminal commands and appearance | `interfaces/cli/commands/`, `interfaces/cli/ui/` |
| Telegram remote frontend | `interfaces/telegram/` |
| Headless output and options | `interfaces/headless/command.py` |
| Document creation/editing | `infrastructure/documents/`, `infrastructure/tools/files/docx_tool.py` |
| MCP and language servers | `infrastructure/tools/mcp_client.py`, `lsp_client.py` |
| Test groups and smoke checks | `tests/conftest.py`, `tests/markers.py` |
