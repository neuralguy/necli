# necli technical documentation

> This document describes the internals of the project. For installation, first launch, and a short reference, use [README.md](README.md).

necli is a terminal AI agent with an interactive CLI, a headless mode, and a Telegram bridge. All interfaces share the same agent core, API providers, tools, and session storage.

An LLM client that calls providers directly over httpx and signs in to ChatGPT through browser OAuth: native function calling end to end (the fenced `:::call` protocol was removed in 2.0), streaming with inline execution of native tool calls, an agent loop without an iteration limit, up to 100 tasks per subagent call with git worktree isolation, DAG dependencies, presets, and phased orchestration (phases in a single call), a planner, skills, native `.docx` and `.pptx` engines (creation, editing, inspection, rendering), long-term memory across sessions with facts saved manually by the main agent, insights across all sessions (`/insights`), MCP, LSP, hooks (compatible with claude-code), automatic history pruning, automatic `.data/` cleanup, a headless mode for CI, and a Telegram mirror.

Python ≥ 3.10. Dependencies are managed with `uv`.

## Quick start

```bash
# Installs the application dependencies from uv.lock.
uv sync

# Add the development tools for tests and static analysis.
uv sync --extra dev

# CLI (interactive prompt_toolkit shell)
uv run python src/main.py cli --api openai

# Headless (CI / pipe / cron)
printf "count the .py lines" | uv run python src/main.py run --quiet --allow-all
```

API keys, provider definitions, and model routers are stored in `.data/apis.json` (`providers` / `keys` / `routers`). ChatGPT OAuth tokens live separately in `.data/chatgpt_auth.json`. Sign-in, sign-out, and the remaining settings are available through `/api` and `/models` inside the CLI.

## Contents

- [Project structure](#project-structure)
- [Entry points](#entry-points)
- [Development and checks](#development-and-checks)
- [Architecture](#architecture)
- [Configuration and `.data/`](#configuration-and-data)
- [API providers](#api-providers)
- [Agent loop](#agent-loop)
- [Tool call format](#tool-call-format)
- [Tools](#tools)
- [Modes (agent / planning / swarm)](#modes-agent--planning--swarm)
- [Planner](#planner)
- [Sessions, tokens, cost](#sessions-tokens-cost)
- [Slash commands](#slash-commands)
- [Subagents](#subagents)
- [Skills](#skills)
- [Memory](#memory)
- [Hooks](#hooks)
- [Session notes](#session-notes)
- [MCP](#mcp)
- [LSP](#lsp)
- [Telegram bridge](#telegram-bridge)
- [Headless / CI](#headless--ci)
- [Permission system](#permission-system)
- [UI and themes (CLI)](#ui-and-themes-cli)
- [Logging](#logging)
- [Insights (/insights)](#insights-insights)

## Project structure

```
src/  (entry point: src/main.py)
├── main.py                       # Click CLI (cli / run); raises RLIMIT_NOFILE
│
├── necli/                          # umbrella namespace of the distribution (import necli.*)
│   └── __init__.py
│
├── _bundle/                        # bundled resources (skills/default, agents),
│                                   # seeded into ~/.necli on first launch
│
├── hooks/                        # hooks (compatible with claude-code)
│   ├── runner.py                 # hook execution (subprocess/HTTP) + result reduction
│   ├── matcher.py                # matcher wrappers and permission-style if filter
│   └── schema.py                 # HookSpec, HookMatcher, HookOutcome
│
├── prompts/                      # all model-facing instructions and context formatters
│   ├── native.py                 # core native function-calling policy
│   ├── system.py                 # final system prompt composition (env/skills/MCP/memory)
│   ├── context.py                # conversation, plan, background, hook, and tool reminders
│   ├── session.py                # history compression and /reflect prompts
│   ├── notices.py                # mode switch notices
│   ├── subagents.py              # subagent workspace policy and coordination reminders
│   ├── goal.py                   # isolated read-only goal-evaluator prompt
│   ├── commit_agent.py           # autonomous commit-agent instructions
│   ├── helpers.py                # isolated image, recap, and mascot prompts
│   ├── user.py                   # named user role prompt library (.data/prompts/)
│   ├── memory.py                 # model-assisted memory cleanup prompt
│   ├── insights.py               # /insights analysis prompt
│   └── skills.py                 # skill activation and deactivation context
│
├── agent/                        # agent loop and application layer
│   ├── bootstrap.py              # composition root: create_runtime / create_agent_run
│   ├── planner.py                # Plan, plan tool commands, .plan.md
│   ├── workspace.py              # task-local working directory and path resolution
│   ├── json_parser.py            # JSON extraction from model response text
│   ├── loop.py                   # run_agent / run_agent_interactive (unlimited iterations)
│   ├── runner.py / runtime.py    # AgentRun owns the turn; AgentRuntime owns services (DI)
│   ├── turn.py                   # AgentTurn — explicit state machine of one turn
│   ├── conversation.py           # ModelConversation — run-scoped provider history
│   ├── streaming.py              # ResponseAssembler / StreamingToolPipeline (no UI)
│   ├── models.py / exceptions.py # typed turn objects and app layer errors
│   ├── events.py                 # typed AgentEvent + EventSink + dispatch_event
│   ├── context.py                # AgentContext in a ContextVar (use_agent_context)
│   ├── stream.py                 # LiveStream with inline execution of native calls
│   ├── stream_parser.py          # cleans native-tool streaming text for display
│   ├── native_tool_stream.py     # incremental parser of native tool calls from SSE
│   ├── executor.py               # _execute_single + permission policy
│   ├── messages.py               # build_first_message / nudge / fs delta / session notes
│   ├── sanitizer.py              # model response cleaning
│   ├── think.py                  # provider reasoning previews
│   ├── working.py                # WorkingRound — live work block (tokens, time)
│   ├── subagent_api.py           # sub-session launch (ApiSession per task) + DAG waves
│   ├── subagent_git.py           # git worktree isolation per task
│   ├── subagents/                # models, DAG scheduler, progress, presets,
│   │                             # result formatting, orchestrator
│   ├── agent_presets.py          # presets from .data/agents/<name>/AGENT.md
│   ├── fs_watcher.py             # metadata changes for files used by the agent
│   ├── project_stats.py          # StepTracker for change tracking
│   ├── commit_agent.py           # commit generation for /commit
│   └── telemetry.py              # turn/round tracking for structured logging
│
├── telegram/                     # Telegram bridge (full remote frontend)
│   │                             # bridge, event_mirror, presenter, commands, callbacks,
│   │                             # keyboards, input, status, views, background_views,
│   │                             # subagent_views, providers, provider_models, credentials,
│   │                             # models_menu, routers_menu, parameters, menu_helpers,
│   │                             # menu_state, view_helpers, constants
│
├── apis/                         # API providers and integrations
│   ├── model_catalog.py          # configured model lookup, fallback catalog, pricing
│   ├── registry.py               # load_all, get_provider, resolve_api_model
│   ├── agent_adapter.py          # ApiSession, api_send_message, compress, api_recap
│   ├── helper_models.py          # helper/image model routes
│   ├── router_provider.py        # ordered fallback across provider/model
│   ├── base.py                   # BaseProvider — httpx SSE + native tool calls
│   ├── messages.py               # SystemMessage / HumanMessage / AIMessage / ToolMessage
│   ├── stream_response.py        # streamed provider response assembly
│   ├── chatgpt_usage.py          # ChatGPT subscription usage reporting
│   ├── _retry.py                 # throttle/retry over non-stream and stream
│   ├── _context_pruner.py        # prunes stale read/tool results from history
│   ├── models.py                 # ApiProviderDefinition / ApiModelInfo
│   ├── tool_schemas.py           # OpenAI-style schemas + agent/planning filter
│   ├── config.py                 # apis.json / config.json
│   ├── model_discovery.py        # auto-discovery of provider models
│   ├── mcp_client.py             # MCPManager + registration in TOOL_REGISTRY
│   ├── lsp_client.py             # LSPManager + symbol-reference lookup
│   └── providers/                # openai_provider / anthropic_provider /
│                                 # chatgpt_provider / custom_provider
│
├── commands/                     # entry points and slash commands
│   ├── update.py                 # update check: HEAD vs origin/<default>, offer on login
│   ├── interactive.py            # main CLI loop (including _maybe_auto_compress)
│   ├── headless.py               # `run` command (CI)
│   ├── slash.py / slash_handler.py
│   ├── registry.py               # single registry of slash commands (metadata → help/completer)
│   ├── agent_queue.py            # strictly sequential queue of agent turns
│   ├── interactive_state.py / interactive_status.py
│   ├── permission_prompt.py
│   ├── helpers.py
│   ├── onboarding.py
│   ├── git_ops.py                # backend for /git (diff, commit, stash, reset, history)
│   ├── goal.py                   # backend for /goal (evaluator selection, read-only review)
│   └── menus/                    # agents, api, autoprune, display, git, helpers, help,
│                                 # insights, lang, lsp, mcp, memory, notifications,
│                                 # params, permissions, prompt, proxy, routers,
│                                 # settings, skills, stats, telegram, themes, tools,
│                                 # ui_customization, _editor, _style
│
├── config/                       # settings and paths
│   ├── logger.py                 # loguru configuration (layers, rotation, request_id)
│   ├── frontmatter.py            # shared parser for YAML-like frontmatter
│   ├── settings.py               # config.json get/set/cache
│   ├── display.py                # per-block full rendering selection for compact/full views
│   ├── paths.py                  # .data/, sessions/, skills/, memory/, ensure_dirs
│   ├── constants.py              # shared immutable model, terminal, traversal, and tool-policy values
│   ├── autoprune.py              # context-pruning settings and scopes
│   ├── data_cleanup.py           # automatic .data junk cleanup at startup (once a day)
│   ├── themes.py                 # 8 built-in themes + semantic roles
│   ├── permissions.py            # scopes session/process/forever
│   ├── mcp.py / lsp.py / hooks.py / pinned.py
│   ├── ui.py                     # supported UI settings and tool display metadata
│   ├── i18n.py                   # interface translations (en/ru)
│   ├── atomic.py                # atomic_write_text / atomic_write_json
│   ├── _sync.py                  # synchronized decorator, set_enabled helper
│   └── locales/                  # en.py / ru.py
│
├── session/                      # sessions and persistence
│   ├── session.py                # Session, _compute_cost, compress_reset
│   ├── storage.py                # save/load/list_sessions/get_statistics
│   ├── message.py / tokens.py / time.py
│   ├── compression.py            # persisted compression records
│   └── notes.py                  # session notes (session_notes.md)

├── skills/                       # skill discovery and management
│   └── manager.py                # bundled + user skills, activation state
│
├── memory/                       # long-term agent memory (see the Memory section)
│   ├── memdir.py                 # CRUD of memory files + format_memory_block
│   ├── extract.py                # validation of model memory audit decisions
│   └── cleanup.py                # model-assisted deduplication/cleanup once per 3 days
│
├── insights/                     # all-session analysis and standalone HTML reports
│   ├── sessions.py / metrics.py  # persisted-session transcript and local aggregates
│   ├── schema.py                 # strict model response schema and parser
│   ├── renderer.py / report.py   # template rendering and report persistence
│   ├── service.py                # report generation workflow
│   ├── templates/report.html     # standalone report markup
│   └── static/report.css / report.js
│
├── docx_engine/                  # native .docx engine (OOXML, local package)
│   ├── parse.py / scan.py        # reading: block model + byte-exact <w:body> scanner
│   ├── patch.py / generate.py / text_patch.py  # surgical assembly of the resulting .docx
│   ├── blank.py                  # empty document template
│   ├── mathml.py                 # LaTeX ⇄ MathML ⇄ OMML formulas
│   ├── chart.py                  # charts (+ embedded xlsx)
│   ├── notes.py / sources.py     # footnotes/endnotes, bibliography
│   ├── section.py / theme.py / watermark.py / protection.py
│   ├── ink.py / symbol_fonts.py / xml_utils.py / models.py
│   └── cli.py                    # JSONL bridge for the agent
│
├── pptx_engine/                  # native .pptx engine (pure Python, local package)
│   ├── __init__.py               # public API
│   ├── engine.py                 # editing: elements, slides, transformations
│   ├── operations.py             # declarative operations (JSONL protocol)
│   ├── parser.py / models.py     # slide XML parsing → model
│   ├── render.py                 # render tree + SVG/PNG previews
│   ├── constants.py              # shared engine constants
│   └── archive.py / xmlutil.py   # ZIP package, XML helpers
│
├── tools/                        # tool packages and standalone tool handlers
│   ├── runtime/                  # execution infrastructure and shared runtime models
│   │   ├── registry.py / execution.py / tool_calls.py / arg_validation.py
│   │   ├── cancellation.py / background.py
│   │   └── models.py / result_cache.py / expand_result.py
│   ├── files/                    # read, create, patch, grep, DOCX, and PPTX tools
│   │   ├── read.py / create_file.py / patch.py / grep.py
│   │   └── docx_tool.py / pptx_tool.py
│   ├── web/                      # web search, page retrieval, and image search tools
│   │   └── web_search.py / web_fetch.py / image_search.py
│   ├── shell.py / poll.py / memory_tool.py / skill_tool.py
│   ├── plan.py                   # stateful plan tool handler (shared runtime)
│   └── subagent_specs.py
│
├── ui/                           # terminal input/output (prompt_toolkit)
│   ├── agent/                    # presentation of agent events: tool_view, stream_view,
│   │                             # stream_blocks, replay, render_store, subagent_view,
│   │                             # subagent_display, plan_view, background_view, goal_view,
│   │                             # diff, markdown, presenter, theme_preview,
│   │                             # RichAgentPresenter (typed events → terminal)
│   ├── shell.py                  # persistent Application + static/dynamic zones
│   ├── shell_keys.py             # keyboard bindings (ShellKeyBindingMixin)
│   ├── shell_layout.py           # layout, overlays, budgets (ShellLayoutMixin)
│   ├── shell_output.py           # output, dynamic zone, static zone, status (ShellOutputMixin)
│   ├── overlay.py                # base Overlay contract
│   ├── buffer_editing.py         # readline-like editing operations
│   ├── submissions.py            # message types coming from the UI
│   ├── text_layout.py            # word-wrap, clip, WordWrapProcessor
│   ├── text_styles.py / syntax.py # text styling and syntax highlighting
│   ├── terminal.py               # color depth detection, term_size
│   ├── rows.py                   # RowGroup for rows below the frame
│   ├── rendering.py              # RichBridge, ansi_rows
│   ├── overlays.py               # interactive widgets of the bottom zone
│   ├── prompt.py                 # clipboard/images/echo over Shell
│   ├── completer.py              # slash + file autocomplete
│   ├── menu.py / poll.py / file_context.py
│   ├── clipboard.py / clipboard_copy.py / formatting.py
│   ├── task_indicator.py         # live task indicator
│   ├── mascot_talk.py / mascot_phrases.py / mascot_hooks.py  # terminal companion
│   ├── _keyreader.py / _filters.py
│   ├── focus.py / notifications.py
│   └── terminal_title.py
│
└── .data/                        # runtime state (see the Configuration section)
```

## Entry points

`src/main.py` is a Click group of commands. Run commands from the source tree with `uv run python src/main.py <cmd>`:

| Command | Purpose |
|---|---|
| `cli` | Main TUI on a persistent prompt_toolkit Application (no `rich.live.Live` in the render path). |
| `run` | Headless: one agent pass, result to stdout, exit code 0/1/2. |

`cli` options:

| Flag | Purpose |
|---|---|
| `--api, -A` | Activate a provider for this run (`--api openai`). |
| `--model, -m` | Model (id or display name). |
| `--workdir, -w` | Working directory (defaults to `cwd`). |
| `--resume, -r` | Restore a session by id or prefix and display its full visible history. |

At startup `src/main.py` raises `RLIMIT_NOFILE` to 8192, because httpx streams plus many open session files quickly hit the default 1024 on Linux.

`run` options (see `commands/headless.py`): `--model/-m`, `--workdir/-w`, `--api/-A`, `--base-url`, `--key`, `--json`, `--full-json`, `--quiet/-q`, `--timeout`, `--allow-all`. `--base-url` with `--model` (and optionally `--key`) runs once against any OpenAI-compatible endpoint without saving anything to config; `--key` alone overrides the key of the selected provider in memory (`NECLI_API_KEY` is used when `--key` is omitted). `--api` and `--base-url` are mutually exclusive. `stdin` is picked up when it is not a tty. Exit code is 0/1/2. On completion in reduced mode a summary `✓ Worked <time> ⎿ N⟳ · M🛠 · ↑in ↓out` is printed to stderr. `--full-json` writes a full report to stdout (all model responses and tool calls with arguments and output, each event once, without duplicating history) and is mutually exclusive with `--json`.

## Development and checks

Dependencies and development tools are declared in `pyproject.toml`, and exact versions are pinned by `uv.lock`. The full set of checks must run in a synchronized environment:

```bash
uv sync --extra dev
uv run ruff format --check src tests
uv run ruff check src tests --no-cache
uv run pytest -q
```

The formatter and linter apply to all modules and tests. The test configuration adds `src/` to the import path automatically and enables `asyncio` support, so setting `PYTHONPATH` manually and installing test plugins is not required.

## Architecture

Two frontends over one core (`agent/` + `apis/` + `tools/` + `session/`):

- `commands/interactive.py` — TUI with a persistent prompt_toolkit Application (`ui/shell.py`) and a sequential queue of agent turns (`commands/agent_queue.py`).
- `telegram/` — the Telegram bridge, event mirror, menus, and background work viewers

Custom message classes (`SystemMessage` / `HumanMessage` / `AIMessage` / `ToolMessage`, plus `AIMessageChunk` with `__add__`) are defined in `apis/messages.py`. Shared logic for streaming, retry/throttle, native tool calls, and multimodal attachments lives in `apis/base.py:BaseProvider`, including the shared `httpx.AsyncClient` kwargs builder (`_http_client_kwargs`: timeout, limits, explicit proxy, `trust_env=False` so environment proxies never leak into API calls). Providers inherit from it: `openai_provider`, `anthropic_provider`, `chatgpt_provider`, `custom_provider`.

## Configuration and `.data/`

All persistence lives in `.data/` next to the project (`config/paths.py`; the base directory is `.data` next to the code, or `NECLI_HOME`; in frozen mode it is `~/.necli`):

```
.data/
├── config.json                # main config (config/settings.py)
├── apis.json                  # providers, keys, and routers (providers / keys / routers)
├── chatgpt_auth.json          # ChatGPT OAuth tokens (0600)
├── ui.json                    # overrides of tool symbols/labels/colors + limits
├── hooks.json                 # hooks (see the Hooks section)
├── mcp_servers.json           # MCP servers
├── lsp_servers.json           # LSP servers (optional, defaults exist)
├── pinned_sessions.json       # pinned sessions (not removed by automatic cleanup)
├── .last_cleanup              # marker of the last .data automatic cleanup (once a day)
├── update_check.json         # update check cache (last_check, offered_sha)
├── history                    # prompt_toolkit input history
├── clipboard_images/          # images pasted via Ctrl+P
├── uploads/                   # cache of uploaded images (e.g. from Telegram)
├── subagents/<run-id>/        # subagent run directories (shared.md, worktrees)
├── agents/<name>/AGENT.md     # subagent role presets
├── prompts/<name>.md           # named user role prompts (see the Configuration section)
├── memory/                    # long-term project memory + _global (see the section)
├── insights/report-*.html     # HTML reports of the /insights command
├── skills/user/<name>/SKILL.md # user skills (see the section)
└── sessions/<id>/
    ├── history.json           # full session messages
    ├── summary.json           # cost/token aggregates
    ├── .plan.md               # active plan (if any)
    └── session_notes.md       # session notes (see the section)
```

**Automatic `.data/` cleanup** (`config/data_cleanup.py`) runs silently in the background at startup, no more than once a day (marker `.last_cleanup`), with a safe retention policy:

- sessions older than 30 days are deletion candidates, but the last 100 and all pinned ones are kept;
- empty session directories are removed;
- `subagents/` older than 14 days;
- `clipboard_images/` and `uploads/` older than 7 days;
- root junk via `_clean_root_junk()`: `_git_stats.py`, `api_providers.json`, `diff_target.txt`, `docx_reference.docx`.

Configs, registries, `agents/`, `skills/`, `prompts/`, and `memory/` are left untouched.

Key `config.json` fields (see `config/settings.py`):

Custom role instructions are managed through `/settings` → Model → Model prompts and stored as named Markdown files in `.data/prompts/` (or in the `NECLI_HOME` directory). The menu creates, selects, previews, edits, and deletes saved prompts and can disable prompt injection globally. The selected name is stored in `active_user_prompt`; when injection is enabled, its non-empty content replaces the built-in role block at the start of the system prompt. An empty selection, empty active file, or disabled setting keeps the built-in role. Existing `.data/user_prompt.md` content is migrated once to an available `prompts/default*.md` name and selected automatically when no prompt is already active. `/settings` → Memory offers a memory toggle, viewing of entries, editing via `$EDITOR` (`nano` by default), and deletion of project/global memory entries.

| Field | Purpose |
|---|---|
| `active_api`, `active_api_model` | Current provider and model. |
| `tool_permissions` | Persistent tool permissions. |
| `theme`, `theme_custom` | Active theme and role overrides. |
| `telegram_bot_token`, `telegram_chat_id`, `telegram_enabled`, `telegram_silent_mode` | Telegram bridge and buffered delivery of turn messages. |
| `notifications_enabled` | Desktop notifications when a long turn finishes (`True` by default). |
| `update_check_enabled` | Background update check and offer after login (`True` by default, see "Update check"). |
| `temperature`, `max_tokens` | Optional generation parameters omitted by default so the provider chooses its own values. |
| `stream_idle_timeout` | Maximum wait for the next stream chunk, 1–3600 seconds (`180` by default). Changed via `/settings` → Model → Parameters. |
| `tools_strict` | Strict function calling for native schemas (`True` by default): all objects get `additionalProperties: false`, all fields move into `required` with nullable types, and `strict: true` is set. Tools with free-form objects (docx, subagent) stay non-strict; MCP schemas are not transformed. |
| `disabled_tools` | List of tools disabled by the user. |

Providers and keys live in `.data/apis.json` (`providers` / `keys` fields). ChatGPT OAuth tokens are stored separately in `.data/chatgpt_auth.json`, written atomically with `0600` permissions, and are not part of API key rotation. Regular settings are accessed via `config.get(key, default)` / `config.set_value(key, value)`. The dictionary is cached, and mutations go only through `set_value`.

## API providers

A provider is described by `ApiProviderDefinition` (`apis/models.py`). The loader in `apis/registry.py`:

1. Reads built-in templates from `apis/definitions/*.json` when the directory exists.
2. Overlays user definitions from `.data/apis.json["providers"]` (keys are in `["keys"]`); onboarding presets are in `commands/onboarding.py:_PROVIDER_PRESETS`.
3. Normalizes the `(type, api_format, base_url)` triple to canonical form (`apis/registry.py:_normalize_provider_wire`, supported formats and canonical pairs live in `apis/models.py:SUPPORTED_API_FORMATS` and `API_FORMAT_WIRING`): generic providers are either `openai` (`openai_compatible`) or `anthropic`; legacy `type: google` is migrated to OpenAI-compatible with the `.../v1beta/openai/` base URL; on a `type`/`api_format` conflict the format wins with a warning.
4. Selects a factory: `router` and `chatgpt` by `type`, everything else by `api_format` — `anthropic_provider` for Anthropic Messages API, `openai_provider`/`custom_provider` for OpenAI-compatible Chat Completions through `BaseProvider`. ChatGPT uses the Responses endpoint and an OAuth bearer token and is managed through a separate connect flow, not the generic add/edit provider menus.

`apis/chatgpt_auth.py` implements OAuth 2.0 Authorization Code + PKCE. Sign-in is the first separate row of the main `/api` menu, not part of adding a user provider. ChatGPT is excluded from the regular list: after sign-in, the same top row becomes `ChatGPT OAuth` and opens a reduced menu with use / models / sign out. Each new attempt stops the previous callback for this process before rebinding to `127.0.0.1:1455`. The browser opens `auth.openai.com`, the callback checks `state`, and access and refresh tokens are then stored separately. The access token is refreshed proactively and once more after the first HTTP 401. `apis/providers/chatgpt_provider.py` converts internal messages and native function tools into Responses input items, sends `ChatGPT-Account-Id`, and requires streaming transport for every call, including native subagent tool calls; by default, every response uses a separate SSE request. The experimental persistent WebSocket can be enabled only explicitly with `extra.websocket: true` in the provider definition. A successful `response.completed` then stores `previous_response_id`, and the next `response.create` in the same history contains only new input items. Continuations with `function_call_output` send the complete call history because the backend sometimes loses the tool-call association behind `previous_response_id`, which otherwise causes HTTP 400. Damaged or duplicate tool output without a matching call is stored as user context instead of an invalid Responses item. `response.incomplete` is a normal terminal event and passes its limit reason to the agent loop. If opening the experimental WebSocket fails before the response starts, the provider switches to SSE; an HTTP 401 during the handshake refreshes the OAuth token once. Both transports use one converter from Responses events to `AIMessageChunk`, verify that a terminal event exists, and classify temporary HTTP and Responses errors for retry. The built-in Sol, Terra, and Luna models have an official 1.05-million-token context and standard short-context API prices per 1 million tokens; this is a reference estimate because OAuth requests consume the subscription limit rather than being billed as API calls. `apis/chatgpt_usage.py` reads subscription rate limits from `backend-api/wham/usage`, determines the five-hour and weekly windows from their durations, and caches their remaining percentages. All OAuth limit labels display the five-hour and weekly remainders with countdowns to their respective resets, such as `80%-3:34h|60%-4:13:33d`; countdowns fall back to `5h` and `1w` when reset timing is unavailable. Refreshing runs in the background at startup and after opening `/api` or `/models`, without delaying the first menu render, and after every completed response. The same cache is used by the top OAuth row in `/api`, the ChatGPT section in `/models`, and the status line above input; UI subscriptions redraw the status after the background request finishes.

The shared stream wrapper `apis/_retry.py` controls all providers uniformly. Waiting for the next `AIMessageChunk` is limited by `stream_idle_timeout` (180 seconds by default), so a short reasoning pause is not treated as a network failure. Every API failure, including HTTP rejections, transport errors, timeouts, and interrupted streams, is retried with the same backoff schedule before it is reported. A retry does not roll back text that has already been shown. If all attempts stop after receiving data, the wrapper returns the longest partial response as incomplete and the agent loop continues it instead of losing the result and immediately reporting `API connection error`. An incomplete native tool call is discarded to prevent execution of damaged arguments. OpenAI-compatible, ChatGPT Responses, and Anthropic providers explicitly set terminal/incomplete metadata from their protocol events. For ChatGPT, an early response close also closes the persistent WebSocket, so retry never reuses a connection with an unread response.

Instances are cached by `(provider_id, model_id, kwargs)`. Including kwargs in the key prevents parameterized calls from creating a new instance with a fresh `session_id` and disrupting the prompt cache. `reload_providers()` clears the cache and is needed after changes through `/api`.

`/settings` → Helper models stores one LLM helper route and one image-model route. Each of `/compress`, `/autoprune` LLM compression, background recaps, `/poke`, `/commit`, `/reflect`, and `/insights` independently selects the helper or the current agent model. Subagent scout and implementer roles default to helper, while verifier defaults to the active main route. Every subagent task requires one of these roles. Explicit task models, preset models, and main/helper route overrides take precedence. An unavailable helper route resolves to the agent model. Compression uses the same streaming transport and retry/idle-timeout as the main response. The image route has two modes: fallback mode sends an image to the main model first and uses the image model only when that request raises an error; successful response text is never interpreted as a transport failure. All-images mode creates a detailed `<image_descriptions>` block before every main request and does not send the original image to the main model. Both modes work for clipboard images and tool results. Descriptions are stored beside attachments and restored as text after resume. An empty or invalid image-model setting preserves direct delivery to the main model and the existing text-only error fallback.

Onboarding presets (`commands/onboarding.py`): chatgpt (OAuth), openai, anthropic, google (via the OpenAI-compatible endpoint), openrouter, groq, xai, ollama. Any other OpenAI-compatible or Anthropic-compatible endpoint or custom gateway can be added through `/api` (which asks for the API family explicitly) or by editing `.data/apis.json`. The API family can be switched after creation through provider editing; switching families keeps keys, models, and prices but the base URL must match the new family.

Definition fields include `default_headers` (arbitrary HTTP headers) and `extra` for gateway settings without hardcoding: `append_query`, `session_id_header`, `billing_header`, `inject_metadata`, `use_aiohttp`, `system_as_first_message`, `use_bearer_auth`, `prompt_cache`, `extra_body`, `reasoning_models`. `prompt_cache` is a boolean that enables Anthropic `cache_control`. It is enabled by default for native Anthropic and disabled for other providers. Cache pricing uses `cache_creation_factor` (default `1.25`) and `cache_read_factor` (default `0.1`) relative to the normal input price.

A provider can have multiple keys (a list in `apis.json["keys"]`, each with a name, balance, and RPM limit). On rate limiting, the request is automatically retried with the next key. The key balance is reduced after every request (`spend_usage`).

### Model fallback routers

The `/models` picker ends with a blank separator, Refresh models from API, and router management. Refresh uses the same add-only or replace menu as `/api`, requests all configured API providers concurrently with a 5-second total discovery deadline per provider, cancels requests that exceed the deadline, reports each outcome, and reopens the picker. ChatGPT OAuth uses its bundled catalog and is excluded from API discovery

A router is a named, ordered list of `provider_id` / `model_id` pairs stored in `.data/apis.json["routers"]`. CRUD and record normalization live in `apis/config.py` (`list_routers`, `save_router`, `move_router_route`, `remove_router`). The UI in `commands/menus/routers.py` is available from the router-management entry in `/models` and allows:

- create a router from two or more models of enabled providers, including models from different providers;
- change routes and their order, set an optional response timer in seconds, and toggle sequential or simultaneous requests
- delete any router, including the active one. Deleting the active router selects its first underlying model
- filter models by name, id, or provider. In multi-select, list focus and search focus are separate: `Tab` switches focus, `Space` selects a model in the list and enters a space only in the search field.

`apis/registry.py:_load_routers_definition` publishes enabled routers as models of the virtual `routers` provider. A router's context window is the minimum among its available models, and catalog prices come from the first available model.

`apis/router_provider.py:RouterProvider` uses sequential requests by default. Each request starts at the first route and advances on errors before the first stream chunk or when the optional `timeout_seconds` deadline expires. The timer includes provider retries and stops after the first chunk. For non-stream `ainvoke`, it limits the complete response wait. Empty input or zero disables the timer in menus and is stored as `null`

With `parallel: true`, all routes start together. The first successful stream chunk or complete non-stream response wins, and all other requests are cancelled and their streams closed. Failed attempts do not prevent another route from winning. Each contender uses the configured deadline. After streaming starts, errors propagate without mixing responses or restarting fallback. Cancellation aborts all contenders and never triggers fallback

A router's balance is the sum of the balances of its unique participating providers. `RouterProvider` remembers the provider that actually handled the request, so `spend_usage` charges only the key that was really used.

Each model has `id`, `display_name`, `context_window`, and `input_price` / `output_price` (USD per 1M tokens). If `context_window` is missing (not present in the JSON definition, not returned by auto-discovery, and not entered in the menu), the shared default `config.constants.DEFAULT_CONTEXT_LIMIT` (1M tokens) is used as the single source of truth for `ApiModelInfo`, `apis/registry.py`, `apis/config.py`, `apis/model_discovery.py`, `/api`, the status bar, and `/stats`. It is also the fallback limit in `apis.model_catalog.get_context_limit` for models absent from configuration. On first config load, the old implicit 128K value is automatically migrated to 1M only for models without a separate display name; explicit limits of named models are unchanged. Prices are used by `session/session.py:_compute_cost`: real provider `usage` takes precedence, otherwise tiktoken estimates are used. `cache_read` is subtracted from normal input and billed with the provider coefficient (`cache_read_factor`, default `0.1`); the coefficient and equivalent paid cached tokens are stored in session statistics so recalculation with new prices preserves the discount.

`apis/model_catalog.py` resolves exact configured model identifiers and display names before consulting its verified fallback metadata. Listing combines configured models with current general-purpose fallbacks, while configured context windows and non-zero prices override fallback values

## Agent loop

`agent/loop.py` contains two implementations over the same `apis.agent_adapter.api_send_message`:

- **`run_agent_interactive`** — the main loop with `LiveStream` (`agent/stream.py`). It streams the response, parses native tool calls incrementally through `agent/native_tool_stream.py`, and executes sealed calls inline (speculative execution, except `plan`, `poll`, and `subagent`, which are deferred to the main loop). After each iteration it sends structured `ToolMessage` results to the model as a new message. Iterations are unlimited.

- **`run_agent`** — the headless variant without Rich Live. It is used by `commands/headless.py`.

### WorkingRound (live work block)

`agent/working.py` is one live block covering the entire user turn: all model responses and any number of tool calls. Internal API requests only update the live frame; it is committed to scrollback once when the turn finishes.

It shows:
- An animated `Working` title with a shimmer effect and timer
- The number of model requests (`⟳`), tool calls (`⚒︎`), and main-agent plus subagent tokens in the order `c<cache> ↑input ↓output`
- A long-running tool as a separate live row `🛠 shell · <command> · 12s` in the dynamic zone above Working (`agent/executor.py`, key `"tool"`), shown after 1.5 seconds and removed before the final static block is printed. A collapsed plan panel lives above it (`ui/agent/plan_view.py`, key `"plan"`; see the Planner section)
- If the agent turn ends while background work is still running, the title changes to static `⏳ Waiting` instead of `Worked`. The round remains open and continues when a background result arrives
- A final `✓ Worked 12s` line, or `■ Interrupted` / `■ Stopped`
- A summary persisted in the session as a message with role `"worked"` and saved in `RenderStore` for Ctrl+O replay

### Background tasks

`tools/runtime/background.py` + `ui/agent/background_view.py` provide background execution of shell commands:

- `background=true` in `shell` arguments starts the command in a daemon thread without terminal input access
- The agent immediately receives a job id without waiting for process startup and continues working
- Completed shell tasks become typed `BackgroundTaskNotification` events through `drain_finished_results()`. The provider adapter serializes each event as a synthetic user message marked `[SYSTEM NOTIFICATION - NOT USER INPUT]` with a `<background-task-notification>` envelope, `task-id`, source `tool-call-id`, status, exit code, elapsed time, command, working directory, summary, output reference, and a tail preview
- Full retained shell output is stored in the receiving agent run's result cache. Notifications carry at most the final 4,096 characters and name `expand_tool_result` as the reader for `output-ref`
- Shell commands and subagent results wake the same supervisor notification channel, using the process-level channel when the runtime has no bound event loop. Results completed during an active agent loop are attached to its next model request. A turn with unfinished background work remains in `Waiting` and resumes automatically when a result arrives. Interrupted turns keep completed work pending for the next real user message. The stable system prompt states that notifications are runtime events and cannot represent user approval, confirmation, or an answer
- `BackgroundTaskView` draws each `background=true` shell command as a cancellable live row below the input frame. Foreground shell calls use managed jobs only for cancellation and remain hidden from background rows. `BackgroundTaskOverlay` provides a full-screen view with autoscrolling, and `Ctrl+X` cancels a focused row, its open overlay, or every running row when nothing is focused. Subagent rows are cancellable the same way. After completion, the live row is removed and the command is rendered once in scrollback through the ordinary shell-tool view
- Streaming stdout/stderr is read in binary chunks of up to 64 KiB and accumulated in a bounded head/tail buffer without a lock per line. The result stores up to 1,000,000 characters with an explicit skipped-output marker, while the live overlay shows the last 50,000 characters
- Frequent output does not create a callback for every line. The ordinary row and open overlay update through a shared UI ticker, and the final change also uses throttled thread-safe invalidation
- `_bg_pump` clears the finish event before enqueueing `SUBMIT_BG_RESUME`. This returns control to the UI loop and prevents a completed task from starting an endless `event.wait()` / `put_nowait()` loop

### Native tool stream

`agent/native_tool_stream.py` is an incremental parser of native tool calls from an SSE stream:

- States: `COLLECTING → SEALED → EXECUTED`
- A call is sealed immediately after receiving a valid JSON argument object, without waiting for the next index or `finish_reason`
- Both delta fragments and cumulative fragments are supported because some proxies send the entire JSON object in every chunk
- Sealed calls execute immediately through `_schedule_native_call`, without waiting for the model stream to end
- Text before a native tool call is finalized in scrollback immediately. While the JSON arguments are being completed, the dynamic zone shows the tool name and received key arguments, except for `read` and `grep`, and file paths inside the working directory are shortened to relative paths

### Key details

- `AgentContext` (`agent/context.py`) stores the plan, working directory, mode (`agent | planning | swarm`), event handler, `step_tracker` (`agent/project_stats.py`), nudge counter, and interruption flags. `StepTracker` captures metadata only for files the model successfully reads, creates, or modifies, then reports later external changes without scanning the whole workspace
- The first round's `agent/messages.build_first_message` adds the unfinished plan and session notes. Dynamic plan/external blocks in later rounds are request-local and are not stored in `ApiSession`; the external block is also removed from provider history, so one-time changes do not mutate a reused prompt-cache prefix
- Automatic continuation: suspected truncation (`is_likely_truncated`) sends `CONTINUE_MESSAGE`; a proxy error (`is_api_proxy_error`) triggers a retry
- Automatic history compression in `commands/interactive._maybe_auto_compress` triggers when `context_tokens / get_context_limit(model) ≥ 0.90`
- Events use the `AgentEventHandler` interface (`agent/events.py`). The default is `RichAgentPresenter`; with the TG bridge active it is wrapped in `TelegramEventHandler`
- Adjacent `read` / `grep` calls in one batch merge into one `show_scan_combined` block (`ui/agent/tool_view.py`). Native streaming accumulates this scan phase until the next different tool or the end of the response. Restored session history reconstructs the same groups in `RenderStore`, starts in the configured compact mode, and remains available to Ctrl+O. The threshold is two scan calls, and `single_line_tools` disables live merging
- Tokens are rendered in the order `c<cache> ↑input ↓output` by Working, the interactive status line, and the row and overlay of each independently attached subagent; Working and the status line include subagent usage, while replay and headless summaries describe the main-agent turn
- Interruptions: `Ctrl+C` sets `ctx.interrupted = True`, closes the stream, and saves the partial response as `[Execution stopped by the user]`

## Tool call format

Native function calling is the only tool protocol (the fenced `:::call` blocks, `/tool_format`, and `tools/call_parser.py` were removed in 2.0).

`BaseProvider` binds JSON schemas from `apis/tool_schemas.py`, and results return to the model as structured `ToolMessage` objects. The native policy lives in `prompts/native.py`, and every other model-facing instruction lives beside it in `src/prompts`. Incremental calls are parsed from SSE by `agent/native_tool_stream.py` and executed speculatively by `agent/stream.py`, except `plan`, `poll`, and `subagent`, which wait for the regular agent tool round.

Details:

- Incomplete or invalid `args` after streaming are not executed. A second non-stream request is not made, avoiding duplicate cost
- `usage` (`input`, `output`, `reasoning`) is passed from the provider response to `Message.usage`

## Tools

The single registry is `tools/runtime/registry.py:TOOL_REGISTRY`. Native JSON schemas are in `apis/tool_schemas.py`.

Full list (`TOOL_REGISTRY` plus loop-level native tools):

| Category | Tools |
|---|---|
| Shell | `shell` |
| Reading | `read`, `grep` |
| Writing / editing | `create_file`, `patch_file` |
| Office | `docx` (create / edit / inspect — native engine, formulas and tables), `pptx` (create / edit / inspect / render / validate — slides, shapes, tables, images) |
| Network | `web_search`, `web_fetch`, `image_search` |
| Meta | `skill`, `poll`, `expand_tool_result` |
| Memory | `memory` with `action=write/list/read/delete` (long-term project memory, see the Memory section) |
| LSP | `lsp_references` |
| MCP | `mcp__<server_id>__<tool_name>` (registered dynamically after `init_mcp_from_config`) |
| Planning | `plan` (task checklist, stateful tool executed through the shared tool runtime) |
| Loop-level native tools | `subagent` (orchestrated in `agent/loop.py`, not in `TOOL_REGISTRY`) |

`plan` is a regular stateful tool whose handler lives in `tools/plan.py` and is registered in `tools/runtime/registry.py`. It receives common schema validation, hooks, execution logging, and a real tool result before it updates the active checklist and `.plan.md`. `subagent` calls are routed by the agent loop to the subagent orchestrator instead of the shared registry.

### Important details

- **`read`** — supports `.docx`, `.pptx`, `.pdf`, images, csv/tsv, and Excel. Limit: `MAX_LINES = 1000` (`tools/files/read.py`). Read-range cache with invalidation when the file changes
- **`grep`** (`tools/files/grep.py`) — content search with regex that automatically excludes dependencies, caches, and hidden directories
- **`patch_file`** — `patches` array with `find` / `replace` pairs. The single form is not supported. Each pair is attempted independently, so all matching pairs are written even if another pair fails. The error names every failed `patches[index]` and includes its FIND/REPLACE content. In the UI, common indentation of multiline FIND/REPLACE blocks and the applied diff is removed only for display. Diff context is shown only for source-code files and selects the structural range that owns each change: Python uses AST ranges, nested control-flow changes include their outer control block, and other code uses balanced braces, indentation, or paragraph boundaries. Non-code files, including text, Markdown, HTML, CSS, and office documents, show only changed lines. Code context permits up to `min(60, max(12, changed_lines * 2))` unchanged lines, while multiline Python object construction and collection expressions of at most 20 lines are shown in full. Comment-only changes, changes inside module/class/function docstrings, and adding or deleting complete Python statements at module or class scope omit surrounding context. Other languages use conservative comment, indentation, and brace-based heuristics for complete top-level declarations. Fuzzy matching accepts one unique whitespace-normalized or high-confidence approximate window, adjusts the replacement for its outer indentation, preserves its line endings, and rejects ambiguous matches. Applied fuzzy matches are marked in the tool result (`tools/files/patch.py`)
- **`docx`** (`tools/files/docx_tool.py`) — native `docx_engine` (a local project package). Actions: `create` / `edit` / `inspect` / `help` (topics `blocks` / `runs` / `edit` / `options`). `mathml.py` handles basic LaTeX, including fractions, roots, indices, matrices, `array` / `aligned` / `gathered`, accents, mathematical alphabets (`\\mathbb`, `\\mathcal`, `\\mathfrak`, `\\mathbf`, `\\mathit`, `\\mathsf`, `\\mathtt`), limits, common operators, and logical symbols (`\vdash`, `\models`, `\varnothing`, `\longleftrightarrow` and their variants). Custom macros and package LaTeX commands are unsupported; an unknown command raises a loud `LatexError`
- **`pptx`** (`tools/files/pptx_tool.py`) — native `pptx_engine` (a local project package). Actions: `create` / `edit` / `inspect` / `render` (SVG/PNG preview) / `validate` / `help`
- **`shell`** — runs from the agent working directory. `cd` and shell composition (`&&`, `||`, pipelines) act within one call. Heavy or long commands can run in the background: `background=true` in `tools/runtime/background.py` runs the task separately and returns the result as a completion notification
- **`web_search`** — DuckDuckGo text search through the required `ddgs` dependency: up to 5 queries per call, up to 5 results per query by default (1–20 allowed). Each query is retried up to two times after a network error, then the final attempt runs. An error for one query does not stop the others; a successful empty response is shown as no results. Page downloading and text extraction are handled separately by `web_fetch`
- **`web_fetch`** — fetches content from one or more URLs and extracts text, with optional raw HTML
- **`image_search`** — searches for images online and downloads them to `assets/images`. Files are named from the search query with spaces replaced by `_` and a sequence number (`query_1`, `query_2`, ...); repeating a query continues the existing numbering without overwriting files
- **`poll`** — asks the user one or more questions, with up to 10 steps and 4 options per step. It automatically refuses in headless mode
- **`expand_tool_result`** — long outputs are truncated with an `expand via call expand_tool_result {"id": "..."}` marker; the model requests the full text by id. The cache is `tools/runtime/result_cache.py` (run-scoped, owned by each agent run)
- The only LSP tool exposed to agents is `lsp_references` (see the LSP section)

**Argument validation** — `tools/runtime/arg_validation.py` validates args against the schema before invoking the handler: aliases for parameter names (`source→path`, `new_name→new_path`, `cmd→command`), type coercion (`"42"`→`42`, `"true"`→`True`), exact diagnostics for required fields and enums. Optional-field defaults live only in the JSON schema (`apis/tool_schemas.py`) as the `default` key: the validator removes provider `null` placeholders and then fills missing optional fields, including nested objects and array items, so handlers read their arguments directly without duplicating fallback values. The strict-mode conversion drops `default`, because Structured Outputs moves every field into `required`.

**Cancellation** — `tools/runtime/cancellation.py` provides `CancellationScope` for interrupting synchronous tools (shell and background tasks) from subagents.

### Read-only / planning mode

`tools/runtime/registry.py` exports `PLANNING_TOOLS` / `SWARM_TOOLS` (`READ_ONLY_TOOLS` is canonical and comes from `config/constants.py`, see the Modes section). Planning mode permits only these tools plus `plan`.

### Call limits

- Main-agent iterations are unlimited. The loop runs until the task is complete or interrupted. Subagent budgets are tiered (`subagent_budgets` in `agent/subagents/scheduler.py`): a single subagent gets 500k active-context tokens and a 1-hour wall-clock budget, a phased run gets 1M tokens and 2 hours. There is no iteration cap
- Up to 100 tasks per `subagent` call, with wave concurrency of `subagent.max_concurrency = 12` (`config/ui.py`)
- Ordinary calls run through `agent/executor` (`execute_and_show_async` → `_execute_single`) with spinner ticks and filesystem change tracking; `subagent` calls are routed by the agent loop to `_execute_subagent_call` instead

## Modes (agent / planning / swarm)

Switch with Tab in the prompt (`commands/interactive.py _toggle_mode`); in Telegram use the `mode` reply button or `/mode` (`telegram/commands.py`, `telegram/status.py`, modes = [agent, planning, swarm]).

| Mode | Icon | Allowed |
|---|---|---|
| `agent` | 🚀 | Full tool set. Default. |
| `planning` | 🧠 | Read-only + planning: `read`, `grep`, `lsp_references`, `memory` (only list/read), `poll`, `skill`, `web_search`, `web_fetch` + stateful tool `plan`. Attempts to call write/shell/etc. return `build_blocked_result` |
| `swarm` | 🔮 | `planning` + `shell` + `subagent` for orchestrating parallel subagents |

The sets come from code (`src/config/constants.py`, `src/tools/runtime/registry.py`):

- `READ_ONLY_TOOLS = {read, grep, lsp_references, memory}`; in planning, `memory` allows only `action=list/read`
- `PLANNING_TOOLS = READ_ONLY_TOOLS | {poll, skill, web_search, web_fetch}`
- `SWARM_TOOLS = PLANNING_TOOLS | {shell, subagent}` (the internal `auto` mode shares the swarm tool set)

When the mode changes, a notice about the new mode is injected into the first message of the new round

## Planner

`agent/planner.py` provides step-by-step plans in the style of Claude Code Plan Mode.

`Plan` stores `goal` and a list of `PlanStep(status=pending|in_progress|done|skipped, notes)`.

The model controls the plan through the native `plan` tool call, for example with arguments `{"action": "create", "goal": "...", "steps": [{"title": "..."}, ...]}`.

Supported actions are `create`, `update` (by `index` or `title`, including batch updates), `add_step`, and `remove_step`. **At least 3 steps** are required. Batch updates are atomic: every target must resolve before any status changes. Only `update` accepts an index list; `add_step` and `remove_step` accept one integer index.

The shared tool runtime validates and executes each plan command through `tools/plan.py`, then updates `.plan.md` in the session directory and returns a normal tool result to the model. Semantic errors, including unresolved indices or titles, leave the active plan unchanged and return an error result. Plan calls are stateful and wait for the regular agent tool round rather than speculative streaming execution. In the TUI, the plan lives in the Shell dynamic zone (`ui/agent/plan_view.py`, key `"plan"`): the collapsed panel shows the title, current step, and next step above Working, while `/plan` expands and collapses the full list. When the plan completes, `render_plan_panel` prints the final completed panel once in static scrollback and the zone disappears; `/new`, `/branch`, and session changes reset the panel. Outside the TUI (headless/TG), the event goes to the existing static `show_plan_update`.

The `prev/current/next` window is injected into the next message through `Plan.render_for_context`.

When the plan completes (`is_complete`), `.plan.md` is deleted. On load (`load_plan_file`), it is restored from Markdown.

If the model works for a long time without tool calls while the plan is unfinished, a reminder nudge is sent.

## Sessions, tokens, and cost

`session/session.py:Session`:

- `id` starts as the technical label `YYYYMMDD_HHMMSS_<uid>`. On the first user message it is renamed to `<slug>_YYYYMMDD_HHMMSS` (`slug` is the first 20 word-like characters). The directory is moved with `shutil.move`
- `messages: list[Message]` has roles `user | assistant | system | tool_result | worked | tool_call`
- `/compress` preserves archived messages and records a summary with its message boundary. It rebuilds the active agent conversation, resets cached provider continuation state, and resets the previous provider-input estimate. Context progress then reflects the summary and active tail, while cumulative input/output tokens and cost remain unchanged. `_compressed_stats` retains aggregates from legacy destructive compression

### Cost

`_compute_cost` prioritizes real provider `usage` (`input`, `output`, `reasoning`, `cache_read`). Without usage it falls back to tiktoken through the input-message buffer. Normal input is charged in full, `cache_read` uses the stored provider coefficient (`0.1` by default), and output uses the output price. The same formula is used in `/stats`, period statistics, and recalculation of saved sessions.

### Automatic compression

`commands/interactive._maybe_auto_compress`:

- threshold `0.90` of `get_context_limit(model)`
- cascade: first try incremental compression (`_handle_compress_incremental`, compress old content while keeping the latest rounds verbatim); if there are too few rounds, use full `compress_reset`
- `compress_reset` serializes history, sends it through streaming `api_compress_history` to the model selected separately for `/compress` or `/autoprune`, and puts the compressed text back as a `system` message
- repeat protection through `_auto_compress_last_msg`
- sends an automatic-compression notification when the Telegram bridge is active

### Persistence

`session/storage.py`:

- `save()` writes `history.json` (full content) and `summary.json` (aggregates). New `tool_result` messages retain structured result metadata, including historical `patch_changes`, so restored patch previews use the exact live hunks and line ranges without reading the current workspace. Legacy text-only patch results retain their summary but do not reconstruct an approximate diff
- `list_sessions()` builds previews from `summary.json` and recalculates `total_cost` using current prices, so old sessions do not become stale when the price list changes
- `get_global_statistics()` / `get_period_statistics(days)` provide data for `/stats`
- `load(prefix)` supports an id prefix or substring for `--resume`

### Context pruning before sending

`apis/_context_pruner.py` removes old tool results from history before a request, saving tokens without losing current context. It works in both formats (text-mode blocks and native `ToolMessage`). Eviction triggers:

- **(A)** a file was overwritten in a later round
- **(B)** the same path was read later (deduplication)
- **(C)** a large read is older than `_KEEP_RECENT_ROUNDS=4` rounds
- **(D)** hard cap: any read/output older than `_HARD_EVICT_ROUNDS=10`
- **(E)** range deduplication: an already-read line range is not sent again if the file has not changed

The current round is untouched. Content is replaced with `[content evicted to save tokens — ...]` and a hint to reread it.

Additional behavior:

- **File read deduplication** — repeated unchanged file ranges are omitted when the feature is enabled
- **Tool folding** — outputs from heavy tools (`shell`, `web_search`, `web_fetch`, `lsp_*`) older than the configured output age are folded into a compact note
- **Old context compaction** — age eviction and mass compaction can be disabled independently, with configurable recent-round and minimum-context thresholds
- **LLM history compression** — one summary pipeline replaces old history while preserving the latest four rounds; it starts when any configured trigger is reached: round interval, absolute token count, or percentage of the current model context limit
- **Skill eviction** — SKILL.md text is evicted after `_SKILL_EVICT_ROUNDS=5` rounds, synchronized with the skill activity window
- **Runtime tool results** — `<runtime_tool_results>` blocks older than the last 3 are compressed into a summary

## Slash commands

The dispatcher is `commands/slash.py:_handle_slash` → `SlashResult`. State and side effects are handled by `commands/slash_handler.py`. Command metadata (name, category, help string) comes from the single `commands/registry.py` registry; `/help` and `ui/completer.py` take the list from there automatically.

**Placement rule:** a new command must be added to `commands/registry.py` (metadata automatically reaches help and completer) and `commands/slash.py` (dispatcher `_handle_slash`). If it changes state or starts async work, it must also be added to `commands/slash_handler.py`. See `AGENTS.md`.

Current full list (`commands/registry.py`, categories from `CATEGORIES`):

| Command | Category | Purpose |
|---|---|---|
| `/new` | session | Start a new chat: clear the session and `ApiSession`, reset session-level permissions and active skills |
| `/branch` | session | Fork the current chat into a new session (history copy) |
| `/commit` | session | Generate a commit through `agent/commit_agent.py` and commit it |
| `/git` | session | Full-screen selection of changed files, paginated diff, commit, stash, commit history with a two-pane view of the selected commit, and reset with mixed/hard selection (`commands/menus/git.py`, `commands/git_ops.py`) |
| `/sessions` | session | Menu of saved sessions with cost/token preview |
| `/compress` | session | Compress history through its selected agent or helper model and save a backup |
| `/reflect` | session | Reflection: the model analyzes the session and proposes an `AGENTS.md` update |
| `/goal` | session | Set a persistent acceptance goal and evaluator model. The focusable goal row remains below activity rows while ordinary user turns run; Enter opens its evaluator action and report history, checking and failed states use subtle yellow and red backgrounds, final responses are reviewed read-only, findings continue the main agent automatically, background waiting defers review, and PASS clears the goal |
| `/api` | model | Provider menu: add/edit providers, keys, active model. The cursor starts on the active-provider row both on entry and when returning from details |
| `/models` | model | Searchable model picker for all enabled providers, concurrent API catalog refresh, and fallback-router configuration |
| `/autoprune` | model | Context-management menu with direct switches for the global state and file-read deduplication, plus detail screens with independent provider scopes and editable parameters for the other features; each applied feature prints a static status with its affected block or round count and saved character count |
| `/proxy [URL\|off]` | model | Set or reset an HTTP(S)/SOCKS proxy for API calls. The configured proxy is the only one used: environment proxies (`ALL_PROXY`, `HTTP(S)_PROXY`) are ignored for API traffic |
| `/permissions` | tools | Allow or deny tools at session / process / forever scope |
| `/tools` | tools | List tools with descriptions and toggles |
| `/skills` | tools | Skills menu: list / create / add / delete |
| `/agents` | tools | CRUD for subagent presets (`.data/agents/<name>/AGENT.md`) |
| `/themes` | display | Select a theme and customize roles |
| `/plan` | display | Expand or collapse the live plan panel |
| `/help` | misc | Help grouped by category |
| `/poke [question]` | misc | Ask an isolated side question without touching main history |
| `/settings` | misc | Grouped settings: LLM/image helper models with per-action routing, params, user role, memory, insights reports, MCP, LSP, language, full blocks, diff view, and fine-grained UI customization with contextual preview |
| `/stats [N]` | misc | Interactive statistics for N days plus all-time statistics, with session / hands / models / tools / history tabs |
| `/insights` | misc | Analyze all sessions and write a standalone HTML report (see the Insights section) |
| `/copy [N]` | misc | Copy the last N assistant responses to the clipboard (1 by default) |
| `/tg` | misc | Telegram bridge: token / chat / connection test / on-off

## Subagents

`agent/subagents/orchestrator.py` + `agent/subagent_api.py` + `agent/subagent_git.py` + `ui/agent/subagent_display.py`.

Up to 100 tasks can be submitted in one call. Each task has its own `ApiSession`, isolated context, and stream. Concurrency is limited by a semaphore (`subagent.max_concurrency` in `config/ui.py`, default 12), so hundreds of tasks can be submitted and drained in batches without 429 errors.

Call forms are normalized by `tools/subagent_specs.py:build_subagent_task_specs`:

- `prompt` — one subagent
- `tasks: [...]` — fan-out of parallel independent tasks
- `phases: [{name, tasks}, ...]` — phased orchestration: phases run in order (phase N+1 starts after N finishes), while agents within a phase run in parallel. One call runs the whole pipeline, and the live panel marks completed phases green

Task fields:

- `prompt` (required)
- `phase` (required for orchestration) — group/stage in the live panel (`Scout`, `Implement`, `Verify`)
- `label` (required) — short 1–2 word task name in the panel. Without `phase` / `label`, the panel shows generic `Agents` / `Sub1`
- `model` (optional) — explicit display name or model id, overriding preset models and route selection
- `role` (required) — `scout`, `implementer`, or `verifier`, controlling execution instructions, tool availability, and automatic routing
- `model_route` (optional) — `auto`, `helper`, or `main`. Automatic scout/implementer use helper and verifier uses current main. Missing helper falls back to main. Precedence is task model > preset model > explicit route > role route, with no model-name intelligence heuristics
- `preset` — preset from `.data/agents/<name>/AGENT.md` (`agent/agent_presets.py`, managed via `/agents`), providing instructions and optionally a model; may be omitted
- `depends_on` — 1-based task indices that must finish BEFORE this task. Their results are injected into the prompt. Tasks without dependencies run in parallel waves, while dependent tasks wait (topological sorting into waves). In `phases`, dependency on the previous phase is added automatically
- `isolate` — `false` by default: subagents write DIRECTLY to the shared working directory, so work must be split into independent slices (each subagent owns its files; no two touch the same path). `isolate=true` gives each task a separate git worktree (see below)

Swarm uses the smallest sufficient pipeline: Implement(helper) -> Verify(main) for known surfaces, or one Scout(helper) -> Implement(helper) -> Verify(main) when investigation is needed. Put all stages whose shape is known in one call. A scout-only first call is appropriate when findings determine implementation decomposition. Parallel implementers require independent write surfaces, usually followed by one verifier depending on all implementers

Main delegates reconnaissance and accepts an evidence-backed verifier PASS without repeating code review or tests. LOCAL failures receive targeted helper fixes, DESIGN failures escalate implementation to main, always followed by a fresh main verifier. Repeated strong implementation/verification failure returns a structured blocker rather than an unlimited loop. These workflow decisions are prompt policy, not a separate automatic workflow engine

Scout maps are navigation hints, not hard read scopes. Existing dependency reports carry compact handoffs without changing the 12000-character dependency context limit. Runtime/API errors create synthetic failed results for dependent tasks without starting their model sessions, while independent tasks continue

Tool access is role-specific. Scout and verifier receive only read-only tools plus `shell`; memory access is limited to list and read actions. Implementers receive all tools except `poll`, `plan`, nested `subagent`, `skill`, and `memory`. The policy is enforced both in schemas and native execution. Scout and verifier prompts prohibit source edits through shell while permitting inspection and verification. The `background` parameter is removed from the `shell` schema, so subagent shell commands always return their result to the subagent's own loop and are not delivered to the main agent as background notifications.

Display: `SubagentTracker` / `SubagentBuffer` provide interactive panels in the lower zone. A phased run attaches one row that opens `SwarmOverlay` (arrow navigation, Enter for task details), while every subagent of a non-phased run attaches its own row naming its role and resolved model and its `c<cache> ↑input ↓output` counts, opening `AgentOverlay` with its execution log. `ui/agent/subagent_display.py` renders the standalone start and completion panels. The incremental log of completed tasks is `progress.md` in the run directory.

Subagent budgets depend on the run size (`subagent_budgets` in `agent/subagents/scheduler.py`): a single subagent gets 500k active-context tokens and a 1-hour wall-clock budget, a phased run gets 1M tokens and 2 hours. There is no iteration cap. When a budget is exhausted, the task ends with an error and completed work is preserved in the final text.

The complete root `AGENTS.md` is loaded automatically into the shared system prompt for main agents, subagents, and the commit agent. It is not repeated in the user message, so agents do not need to read it through a tool. `web_search` is allowed, so subagents can search the web.

Subagent workspace rules, dependency context, presets, and coordination reminders are formatted by `prompts.subagents.build_subagent_system_extension` before being appended to a minimal system prompt (no skills catalog, MCP listing, or persistent memory — the brief already contains what the subagent needs)

### Coordinator pattern (shared names/contracts)

When several subagents must use the same names or signatures, the first task uses a coordinator preset, reads the code, and writes contracts to the shared scratchpad (`.data/subagents/<run-id>/shared.md`), while other tasks with `depends_on: [1]` receive its spec in their prompts. The contract is decided once, avoiding later merge conflicts.

### Git worktree isolation (isolate=true)

`agent/subagent_git.py` creates a separate git worktree for each subagent under `.data/subagents/<run-id>/sub-<N>/` on branch `subagent/<run-id>-<N>`:

- File changes do not flow between subagents and do not touch the main working directory until an explicit merge
- Working-directory substitution uses a `ContextVar` in `agent/workspace.py` (`use_working_dir(path)`). `resolve_path` uses `os.path.normpath`, **not `realpath`,** so `.venv` / `node_modules` symlinks inside a worktree resolve to their caches, while writes do not escape through symlinks. Shell commands start with this cwd. Inherited `VIRTUAL_ENV` and the corresponding `bin` / `Scripts` entry are removed from the child process environment. If the root contains `.venv` or `venv`, `VIRTUAL_ENV` is set automatically and its `bin` / `Scripts` directory is prepended to `PATH`

After completion, the orchestrator:

- automatically commits everything the subagent changed (`git add -A -f` is required, otherwise `.gitignore` would exclude legitimate `.data/` changes)
- removes the worktree directory while leaving the branch
- returns the branch, commit SHA, files, diff stat, and ready-to-run `git show <sha>` / `git log -p <branch>` commands with the current `base_sha` (never hardcodes `main` / `master`)

On the next subagent run, `cleanup_stale_branches()` removes all `subagent/*` branches except the current HEAD, so junk does not accumulate.

The user then decides manually: `git merge`, `git cherry-pick <sha>`, or `git branch -D <branch>`. Merge conflicts belong to the user.

## Skills

`skills/manager.py` + `tools/skill_tool.py`. A skill is a directory with `SKILL.md` and frontmatter:

```markdown
---
name: docx-mastery
description: Complete guide to working with .docx through the docx tool
---
...skill body...
```

Behavior:

- Built-in skills are read directly from `src/_bundle/skills/default`; `.data/skills/default` is not created. User skills are stored in `.data/skills/user` and override built-in skills with the same name
- Skills are discovered by `discover_skills()` and injected into the system prompt through `_build_skills_block()`, so the model sees a catalog with descriptions
- To load instructions, the model calls `skill` with `{"name": "..."}`. Loading the `subagents` skill appends the current complete catalog of enabled providers and their configured model IDs/display names so delegation can select a valid model. Activation through `/skills` injects the body as a user message with the marker `━━━ SKILL ACTIVATED: <name> ━━━`
- The `/skills` menu allows enabling all skills, but only user skills can be created, edited, and deleted
- `reset_active_skills()` is called by `/new`

## Memory

`memory/` is the agent's long-term memory (a port of the Claude Code memory system). It stores facts not inferable from code, git, or `AGENTS.md`: user preferences, work-style feedback, project context, and external references. Files are Markdown with YAML-like frontmatter in `.data/memory/<slug>-<sha1[:10]>` (isolated by working directory), plus global cross-project memory in `.data/memory/_global` (`config/paths.py global_memory_dir`).

Four memory types exist: `user`, `feedback`, `project`, and `reference`.

Three mechanisms (`memory/memdir.py`, `memory/cleanup.py`, `tools/memory_tool.py`):

1. **Prompt injection** — when `memory_enabled=true`, `format_memory_block()` returns pinned or prioritized entries and up to 8 entries lexically relevant to the current user request (limit ~6000 characters), while `prompts.system._build_memory_block` wraps them in `<persistent_memory>` (usage instructions are in the `MEMORY` section of `prompts.native`). File order no longer determines which memories enter the context. When `memory_enabled=false`, the block is not added

2. **Periodic cleanup (disabled)** — the automatic model audit of memory is turned off: `memory/cleanup.py` sets `AUTO_CLEANUP_ENABLED = False`, so `cleanup_due()` always reports `False` and the CLI never launches the background pass. The implementation is kept intact and is re-enabled by flipping that constant to `True`: the audit of global and current project memory then runs in the background at CLI startup no more than once every 3 days (marker `.data/memory/.last_model_cleanup`), merges duplicates, updates or deletes clearly stale entries, chooses `ignore` when uncertain, and touches the marker only after a successful model response

3. **Manual model editing** — the single `memory` tool provides write / list / read / delete actions (`tools/memory_tool.py`). During the current conversation, only the main agent decides when to save or delete a long-term fact. When `memory_enabled=false`, the schema is not sent to the model and a direct call returns `Memory is disabled in /settings`

## Insights (`/insights`)

`src/insights/` owns the all-session analysis workflow. `sessions.py` loads persisted sessions and builds the bounded transcript, `metrics.py` computes local aggregates, `schema.py` defines and parses the structured model response, and `service.py` coordinates the model request. `renderer.py` combines model data with `templates/report.html`, `static/report.css`, and `static/report.js`, then `report.py` writes the standalone file under `.data/insights/`.

The command runs in the background through `commands/menus/insights.py`, reports progress for session loading, metrics, model analysis, and rendering, and leaves long-term memory unchanged. `/settings` → Other → Insights Reports lists saved reports, opens a selected report in `$EDITOR`, and deletes it after confirmation.

## Hooks

`src/hooks/` (`runner.py`, `matcher.py`, `schema.py`) + `config/hooks.py` + `.data/hooks.json`.

Hooks are external commands or HTTP requests invoked at key agent lifecycle events. They can block or supplement agent actions and are compatible with claude-code.

Events (`HOOK_EVENTS`, `src/config/hooks.py`):

| Event | When |
|---|---|
| `PreToolUse` | Before tool execution; may `approve` / `block` |
| `PostToolUse` | After tool execution |
| `UserPromptSubmit` | After receiving the user message and before the first LLM request of the round |
| `Stop` | After the last LLM response, when the agent is ready to finish the round; may cancel completion |

`.data/hooks.json` maps events to matchers and hooks. The file is cached by mtime (`config/hooks.py`, `has_hooks()`), so edits are picked up without a restart.

Contract (compatible with claude-code):

- JSON payload `{event, tool_name, tool_input, ...}` is sent to stdin
- A hook may return **JSON on stdout** with `decision` (`approve` | `block`), `reason`, `continue` (false asks the agent to stop), `systemMessage` (shown to the user), `additionalContext` (added to history), and `hookSpecificOutput.additionalContext`
- Or it may return only an exit code: `0` = ok, `2` = block (stderr becomes the reason), anything else = error (not a block)

The `UserPromptSubmit` payload contains `prompt`, `provider`, and `model`. The `Stop` payload contains `final_response`, `provider`, `model`, `stop_hook_active`, and `stop_hook_count`. If a synchronous `Stop` hook returns `decision: "block"` or exit code `2`, completion is cancelled and its `reason` is sent to the agent as a request to continue the current task. The counter resets after a real tool call; without progress, no more than three continuations are allowed to prevent a faulty hook from creating an infinite loop. `continue: false` takes priority and allows completion.

Hook types (`HookSpec`) are `command` (shell command, 30-second default timeout) and `http` (URL, optional `headers`). Matcher wrappers and the permission-style `if` filter are supported.

Call sites: `tools/runtime/registry.py` (`_run_pre_tool_hooks` / `_run_post_tool_hooks`), `config/hooks.py has_hooks()`

## Session notes

`src/session/notes.py` is a template for the current state and next steps during long autonomous work. File: `<session.dir>/session_notes.md`, created by `ensure_session_notes()` when needed.

The notes block is injected into context through `format_session_notes_block()` (called from `agent/messages.py`), so the model sees the current session state between turns.

The `_TEMPLATE` contains: `# Session Title` (a short descriptive session name, 5–10 words), `# Current State` (active work and next steps), `# Task specification` (the user's request, constraints, and decisions), `# Files and Functions` (important files/functions and why they matter), `# Workflow` (usual commands and how to interpret results), `# Errors & Corrections` (errors, user corrections, and failed approaches), `# Verification` (checks run and verdicts), and `# Worklog` (a short step-by-step work log).

Limits: `_MAX_NOTE_CHARS = 12000` (whole file), `_MAX_MESSAGE_CHARS = 1200` (one message/section in the prompt)

## MCP

`apis/mcp_client.py` + `config/mcp.py` + `commands/menus/mcp.py`. Client for the [Model Context Protocol](https://modelcontextprotocol.io/).

Config: `.data/mcp_servers.json` — `{servers: [{id, command, args, env, enabled, transport: "stdio"}]}`.

The transport is stdio only, through `mcp.client.stdio.stdio_client`. SSE/HTTP is an extension point in `_connect_async`.

`MCPManager` is a singleton with a background asyncio loop in a separate thread. Synchronous `TOOL_REGISTRY` calls reach the async SDK through `run_coroutine_threadsafe`.

At interactive startup, `init_mcp_from_config()` connects enabled servers and registers their tools in `TOOL_REGISTRY` under `mcp__<server_id>__<tool_name>`. JSON schemas enter `get_tool_schemas("agent")` through `get_mcp_tool_schemas()`. They are not injected in planning mode.

The `/mcp` menu provides status list (`●` / `○` / `✗`), add, enable/disable, delete, and reconnect actions.

`shutdown_mcp()` correctly closes `AsyncExitStack` instances and stops the background loop in `finally`.

`CallToolResult.content` is normalized: text → unchanged, image → MIME placeholder, resource → URI. `isError=True` adds the `[MCP tool error]` prefix.

## LSP

`apis/lsp_client.py` + `config/lsp.py` + `commands/menus/lsp.py`. Custom LSP client over stdio JSON-RPC.

`LSPManager` is a singleton with a background asyncio loop in a separate thread, similar to `MCPManager`.

Config is `.data/lsp_servers.json`. If the file is absent, `DEFAULT_SERVERS` are used: `pyright` (Python), `typescript-language-server` (TS/JS), `gopls` (Go), and `rust-analyzer` (Rust). A server is enabled only when its binary is available in `PATH`.

The only LSP operation exposed as an agent tool is **`lsp_references`** (`execute_lsp_references`, `apis/lsp_client.py`). `lsp_definition`, `lsp_hover`, and the combined diagnostics tool were removed. References are read-only and available in planning mode.

The standalone `scripts/diagnostic.py` command runs repository checks and requests LSP findings for one or more paths.

`shutdown_lsp()` correctly stops child processes in `finally`.

## Telegram bridge

Modules: `telegram/bridge.py` (aiogram transport and lifecycle), `telegram/event_mirror.py` + `telegram/presenter.py` (event mirror), `telegram/commands.py` (slash commands and registration), `telegram/callbacks.py` (callback routing), `telegram/keyboards.py` + `telegram/input.py` + `telegram/menu_state.py` + `telegram/menu_helpers.py` + `telegram/view_helpers.py` (keyboards and menu input state), thematic menu modules (`models_menu.py`, `routers_menu.py`, `providers.py`, `provider_models.py`, `credentials.py`, `parameters.py`, and `status.py`), `telegram/views.py` + `telegram/background_views.py` + `telegram/subagent_views.py` (pinnable background-work cards), and `telegram/constants.py`

`TelegramBridge` is a singleton. It starts from `commands/interactive.py` when `telegram_enabled` is true and `telegram_bot_token` plus `telegram_chat_id` are set.

It uses [aiogram 3](https://docs.aiogram.dev/) and provides:

- A sending queue limited to five message chunks per second with automatic splitting of long messages to Telegram-safe chunks, plus direct methods (`send_immediate`, `edit_message_text_by_id`, `pin/unpin`) for messages whose ids are managed by cards
- Optional silent mode that buffers mirrored events during an active agent turn and releases them in order after completion; interactive commands and approval prompts remain immediate
- Parallel reading of `stdin` and `incoming_queue`, processing whichever arrives first
- A typing indicator (`send_chat_action` every 4 seconds) during streaming
- A typing action refreshed while the model streams and stopped when the final response arrives
- Mirroring of reasoning content and final text
- A persistent reply keyboard: [new chat] / [settings, status] / [mode, compress] / [silent mode, stop]
- Routing bot slash commands to the main agent

### Settings menu

The `settings` button opens an inline menu: **[models, providers], [parameters, role]**.

- **Models** — all models from all providers in `provider:model` format, two per row, up to five rows per page; the first row contains [filter, routers], and the last contains paging arrows. The filter accepts user text and searches case-insensitive substrings, like the CLI. Selecting a model switches the active provider and model
- **Routers** — paginated router list ([filter, add] in the first row), with a router card for enable/disable, rename, routes (add through the same model picker, delete with ✕), response timer in seconds, sequential/simultaneous request mode, and delete
- **Providers** — paginated list; provider card for activate, keys (add/primary/name/proxy/balance/rpm/show/delete), provider models (add/edit/remove), editing name/base_url/API family (openai/anthropic, validated), prompt cache, and deletion with name confirmation. The active provider must be switched before deletion
- **Parameters** — reasoning effort (list of values), temperature, and max tokens entered with validation
- **Role** — toggle `user_prompt_enabled`, list named prompts, select the active prompt, and create, edit, or delete saved prompt files through chat

While waiting for input, the menu registers a text listener in the bridge. A normal message goes to the pending input, while ANY `/...` command, including a reply-button press, interrupts waiting and runs immediately. Buttons always take priority over input.

`Stop` is a soft stop: the response finishes but tools no longer execute. An inline `interrupt` button performs a full turn cancellation with escalation levels like Esc-Esc. `Status` collects live-round statistics (time, requests, tool calls, cache/in/out tokens, current activity) plus session data: messages, cost, context bar, and balance.

### Pinnable background-work cards

`views.py` subscribes to lifecycle observers for background shell tasks (`tools.runtime.background.add_job_observer`) and subagent runs (`ui.agent.subagent_view.add_run_observer`). A card is pinned in the chat and lives with its status and output; after completion it is unpinned and the final message is sent to the chat. In a subagent card, buttons page through agents ([◀ agent | agent ▶]) and phases ([◀ phase | phase ▶]); output beyond the Telegram limit is shown from the beginning with a `...N more lines below` marker. Subagents are no longer duplicated in separate presenter messages.

All menu strings are localized (the `tgm.*` keys in en/ru).

The `/tg` menu provides token / chat / connection test / on-off and silent-mode controls without restarting the CLI. Telegram also exposes `/silent` and a reply-keyboard button for the same persistent toggle.

## Headless / CI

`commands/headless.py` implements `uv run python src/main.py run "..."` for CI/CD, pre-commit, cron, and pipes.

There is no prompt_toolkit or Rich Live: final text goes to stdout, progress to stderr, and the exit code is 0/1/2.

`stdin` is picked up when it is not a tty: `git diff | uv run python src/main.py run "commit message"` appends the diff to the prompt.

Options: `--api/-A`, `--model/-m`, `--workdir/-w`, `--base-url` (transient OpenAI-compatible endpoint, requires `--model`, mutually exclusive with `--api`), `--key` (transient key override, `NECLI_API_KEY` fallback), `--json` (structured output `{ok, text, model, workdir}`), `--quiet/-q`, `--timeout`, and `--allow-all` (wildcard `*=allow,process`). In normal mode tool progress is printed to stderr one line at a time; `--quiet` hides progress and the successful run's final answer.

Without `--allow-all`, `NECLI_HEADLESS=1` makes tools in `ask` mode refuse automatically instead of blocking on a TTY menu, and prints a warning to stderr.

It uses the same `agent/loop.run_agent` as interactive mode, without LiveStream.

Examples:

```bash
uv run python src/main.py run "count lines in the project" --quiet
git diff --staged | uv run python src/main.py run "write a commit" --json | jq -r .text
uv run python src/main.py run --api openai --allow-all --timeout 300 "run linters and fix issues"
uv run python src/main.py run --base-url https://api.example.com/v1 --key "$API_KEY" --model my-model "review this diff"
```

## Permission system

`config/permissions.py` provides granular control over tool execution.

| Scope | Storage | Lifetime |
|---|---|---|
| `session` | in memory | until `/new` |
| `process` | in memory | until the CLI exits |
| `forever` | `config.json["tool_permissions"]` | permanently |

Three decisions exist: `ask` (default), `allow`, and `deny`.

Priority: `session > process > forever > "ask"`. The wildcard `"*"` is supported at every level as a fallback for tools without an explicit decision.

In the loop:

- `agent/executor._execute_single` checks `get_decision(tool_name)` before starting a tool
- `deny` immediately returns `ToolResult(status="error")` without execution
- `ask` opens a compact overlay (`ui/overlays.py`) with allow once / session / process / forever and deny once. Long-term denials are changed through `/permissions`
- In headless mode, `NECLI_HEADLESS=1` makes `confirm_tool_call` refuse without blocking

The `/permissions` menu shows all effective decisions with their scope and allows changing or resetting them.

## UI and themes (CLI)

### Shell (persistent Application)

`ui/shell.py` is a persistent prompt_toolkit Application that separates scrollback (static content) from the dynamic zone. It bridges Rich to prompt_toolkit, and the render path contains **no `rich.live.Live`**.

Shell is split into three mixins:

- `ui/shell_keys.py` (`ShellKeyBindingMixin`) — all keyboard bindings: Enter, Tab (mode), Ctrl+C, Ctrl+D, Ctrl+O, arrows, and subagent-row navigation
- `ui/shell_layout.py` (`ShellLayoutMixin`) — layout construction, overlays, budget calculations, and focus
- `ui/shell_output.py` (`ShellOutputMixin`) — dynamic zone, static scrollback, status line, queued messages, and rows below the frame

Helper modules:

- `ui/overlay.py` — base `Overlay` contract for temporary widgets in the lower zone
- `ui/buffer_editing.py` — readline-like buffer editing operations (backspace, delete, word-delete, Ctrl+W/U/K, Home/End, arrows)
- `ui/submissions.py` — normalized message types from the UI (`SUBMIT_USER`, `SUBMIT_SLASH`, `SUBMIT_EOF`, `SUBMIT_INTERRUPT`, `SUBMIT_BG_RESUME`, `SUBMIT_TG`)
- `ui/text_layout.py` — word-wrap, clipping by visible width, `WordWrapProcessor` for prompt_toolkit
- `ui/terminal.py` — terminal color-depth detection, `term_size()`
- `ui/rows.py` — `RowGroup` for interactive rows below the frame (subagents, background tasks)
- `ui/rendering.py` — `RichBridge` (rendering Rich objects as ANSI strings), `ansi_rows()`

`ui/prompt.py` adds clipboard insertion, images, and echo, while `ui/overlays.py` serves interactive lower-zone widgets (`select_menu`, `panel_menu`, `ask_text`, `confirm`). All menus are cards or flat lists with palette, columns, scrolling, and hints. The shared `CardMenu` filters entries like `/models`: the query is split into tokens, and every token must be a substring of label/hint/badge/columns/search fields.

Mascot `/poke` replies expand the answer area downward while no user text is being entered. The full answer stays available until the next submitted user message, while typing and erasing a draft leaves it intact. `/poke` runs independently from the main agent turn queue

### Agent-turn queue

`commands/agent_queue.py` is strictly sequential and preserves every user submission as a separate turn. The input field remains available during an agent response. Up to three recent queued messages or slash commands appear as compact cards above it, with progressively lighter backgrounds from the oldest visible card to the newest. The up arrow recalls the newest queued message or slash command without removing the others; recalling several entries forms a draft stack, so submitting, deleting, or clearing the current one with Ctrl+C restores the previously recalled draft. The input prompt shows how many entries have been recalled into the current draft stack and updates as entries are recalled or restored. The separate status-line count includes only queued user messages, not slash commands. When more entries are waiting than fit as cards, another counter appears above the visible cards.

### Hotkeys and behavior

- `Enter` — send. `Esc+Enter` or `\\` at the end of a line — newline
- `Tab` — cycle mode: `agent ↔ planning ↔ swarm` (icons 🚀 / 🧠 / 🔮)
- `Ctrl+V` — paste text from the clipboard (through `xclip` / `xsel` / `wl-paste` / `pbpaste`)
- `Ctrl+P` — paste an image from the clipboard: it is saved in `.data/clipboard_images/`, with placeholder `[imageN]` in the text. In fallback mode the main model receives it first and the configured image model describes it only when that request raises an error. In all-images mode the image model always produces `<image_descriptions>` before the main request. Without an image model, delivery remains direct and a failed image request receives a text-only error marker
- `Ctrl+O` — toggle expanded/compact replay: redraw the entire session output from `ui/agent/render_store.py` through `ui/agent/replay.py` (full untruncated previews ↔ compact previews). Both `--resume` and `/sessions` rebuild the same store and initially apply `display_full_blocks_compact`; Ctrl+O switches to `display_full_blocks_full`
- `Ctrl+C` is handled as a key event (interrupt turn/input), and `Ctrl+D` exits

Input history is `.data/history`: slash commands are not saved, and identical adjacent entries are not duplicated. Pasted blocks above 5,000 characters retain their full text in the history file but use a compact marker when recalled with Up or shown through history autocomplete, including after restart. Legacy history entries above that threshold are also loaded compactly. Autocomplete is `ui/completer.py`: slash commands + files (`@` prefix)

`commands/menus/git.py` implements full-screen `/git` over Shell Overlay: Tab switches the action header and file list, Space builds a pathspec for commit/stash, the commit message is entered in the same overlay above the overview, and → maps ↑↓ to diff scrolling with line numbers and syntax highlighting by file extension. Working-tree diffs load on demand in 500-line pages as the view reaches the current page end. Selecting a commit opens the same `GitOverlay` in view mode: no checkboxes or actions, commit files on the left, and their diffs on the right (`git_ops.commit_changes`: name-status + numstat + per-file `git show`). Esc returns to the commit list, and R offers reset. The `commands/git_ops.py` backend combines staged, unstaged, and untracked changes, counts `~ + -` lines, uses argv without a shell, and explicitly offers mixed reset preserving working files or hard reset deleting them. Hard reset requires a separate dangerous confirmation.

### Themes

`config/themes.py` provides themes by semantic role (`accent`, `success`, `warning`, `error`, `info`, `magenta`, `purple`, `muted`, `dim_text`, `bar_filled`, `bg_code`, `bg_output`, `bg_select`).

Built-in themes are `dracula` (default), `monokai`, `catppuccin`, `nord`, `gruvbox`, `tokyo-night`, `solarized`, and `one-dark`. Any role can be overridden through `set_custom_color(role, color)`. Code access is `from config.themes import t; t("accent")`. Menu: `/themes`.

### Languages

Interface languages (`config/i18n.py`) are English (`en`) and Russian (`ru`) (`SUPPORTED_LANGS`, `en` by default). The `plural(n, *forms)` function selects a word form by language rules. Translations use `{n|file|files}`-style markup (three forms for Russian and two for English), expanded into a number plus form. Menu: `/settings` → Interface. The same top-level section provides full blocks, patch diff view, and fine-grained `ui.json` customization. The UI editor first groups parameters by purpose: sizes and limits, spacing, symbols and emoji, animation and statuses, diff, tools, responses and Live, and subagents. Numeric values inside a category show measurement units. Moving the cursor shows a human-readable description of the exact effect, the current value, and a separate calculation/example for the selected parameter. The input field filters parameters in the current category by dotted path, human-readable name, description, and current value; a separate `Search all settings` entry uses the same filter across every category. Enter edits, F5 resets the selected value, and Esc first clears the search query and then returns to categories. `tools.*.color_role` parameters use canonical `config.themes.ROLES`; allowed roles are listed once in the description on the right. Every role name, parameter value, and selection-menu item is colored with the corresponding role.

### Limits

Supported UI limits live in `config/ui.py`: panel width, compact preview and head/tail sizes, streaming syntax-highlight threshold, Live viewport sizing, and subagent concurrency and panel sizing. Unknown legacy `ui.json` keys are ignored rather than exposed as working customization.

### Terminal text width

Terminal layout uses the active terminal profile from `wcwidth` for CJK text, emoji sequences, combining marks, clipping, wrapping, and cursor movement. VTE is detected from `VTE_VERSION`, while other supported terminals use `TERM_PROGRAM` or `TERM`. Background rows use erase-to-end-of-line instead of width-dependent space padding

### Desktop notifications

`ui/focus.py` tracks terminal focus through focus reporting (`CSI ?1004`). A `Vt100Input` wrapper removes `\x1b[I` / `\x1b[O]` from input before the vt100 parser, which does not know them, and converts them into boolean state (`is_terminal_focused()`, `None` means the terminal does not report focus). Enabling is tied to raw input mode (`bind_focus_reporting_to_raw_mode` wraps `Input.raw_mode()` / `Input.cooked_mode()`): `\x1b[?1004h` is written only after the tty enters raw mode and is removed (`\x1b[?1004l`) on exit. Otherwise the terminal response would enter cooked-mode echo and print as `^[[I` in the input line, shifting the frame. During `cooked_mode()` (static output through `run_in_terminal`), reporting is suspended while focus state is preserved.

`ui/notifications.py` — `notify_turn_finished(elapsed, cancelled=)` creates a system toast after a normal or interrupted turn when `notifications_enabled` is enabled, the turn lasted ≥ 60 seconds (`MIN_TURN_SECONDS`), the terminal is not focused (`None` is treated as not focused), and at least 5 seconds have passed since the previous notification. Waiting for `poll` does not trigger a notification. Background work still running after the turn (background shell tasks or background subagents, shown as `⏳ Waiting`) also suppresses the toast because the work is not done yet. Delivery uses a daemon background thread: Linux `notify-send -a necli`, macOS `osascript`, and Windows PowerShell toast through the Windows Runtime API. Calls originate in `commands/interactive.py` after `_run_with_interrupt` (normal turns and background-task auto-resume). Toggle through `/settings` → Interface; enabling it sends a test toast.

### Update check

`src/commands/update.py` is a channel for a "git clone without releases or tags": a new version is a commit on `origin/<default>` that is absent from the current HEAD. A startup background task (`commands/interactive.py`, in parallel with MCP/TG) calls `check()`: `git fetch origin <branch>`, then compares with `merge-base --is-ancestor`. If HEAD is strictly behind the remote branch, an offer provides three choices: update now (`git pull --ff-only` + `uv sync` in a subprocess, blocked by a dirty working tree), skip, or skip until the next version (stores `offered_sha` and does not ask again while origin remains there). Divergent histories remain silent because they are normal for a dev clone.

The cache is `.data/update_check.json` (`last_check` / `offered_sha`) with a 6-hour interval. Startup waits ≤ 5 seconds. If no result arrives, the session starts without asking while the background check continues. The offer appears only after Shell starts (`select_menu` overlay). The default branch comes from `symbolic-ref refs/remotes/origin/HEAD`, with `main` as fallback. Disable it with `config.json: "update_check_enabled": false`

## Logging

`config/logger.py` uses loguru. In development, logs are stored in `logs/` at the project root; frozen builds use `$NECLI_HOME/logs` or `~/.necli/logs`. Override the directory with `NECLI_LOG_DIR`.

| File | Contents |
|---|---|
| `logs/api.log` | API requests and model responses |
| `logs/api_raw.log` | Complete API responses formatted as JSON |
| `logs/tools.log` | Concise single-line tool calls with arguments and output limited to 200 characters each |
| `logs/tools_raw.log` | Complete tool names, arguments, and outputs formatted as JSON |
| `logs/<package>/errors.log` | Package errors with source location and tracebacks |
| `logs/<package>/warnings.log` | Package warnings with source location |
| `logs/<package>/debug.log` | Package debug and informational events when debug logging is enabled |

Rules:

- Every log rotates at 1 MB and keeps its three latest rotations in one ZIP archive per log type
- `NECLI_DEBUG=1`, `NECLI_LOG_DEBUG=1`, or a debug console level enables package debug logs
- `NECLI_LOG_CONSOLE` enables diagnostics on stderr at the selected level
- `session`, `turn`, `round`, `request`, `subagent`, and `tool_call` context is passed through `ContextVar`
- Do not read logs in full. Use `tail -n` on the required file or `read` with a line limit
