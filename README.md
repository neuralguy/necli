# necli

[Русский](README.ru.md) | **English**

**necli** is a terminal AI agent for code and documents. One engine powers an interactive CLI, a headless runner for CI, a Telegram frontend, and an HTTP server. The client talks to LLM providers directly over HTTP: no intermediate servers, and your keys stay with you.

## Highlights

- **Any provider in a minute.** Onboarding presets for ChatGPT (browser OAuth sign-in), OpenAI, Anthropic, Google, OpenRouter, Groq, xAI, and Ollama. Any other OpenAI-compatible or Anthropic-compatible endpoint can be added through the `/api` menu.
- **Automatic key rotation.** Multiple keys per provider, each with a name, balance, RPM limit, and optional proxy. On rate limits or exhausted balance, the next visible retry uses the next key automatically. Model requests share one retry policy: up to six retries after the initial request, with the retry counter shown in the terminal UI. With an image helper configured in fallback mode, the first failed photo request goes directly to the helper instead, including incomplete streams. Photos remain in history after successful requests and are replaced with descriptions only after fallback. Permanent HTTP errors are not retried. If image description fails, the error identifies the selected image provider and model
- **Model routers.** Group models from different providers into one entry in `/models`. Use sequential fallback with an optional response timer, simultaneous requests with the first responding model, or automatic complexity-based selection once per user turn using your helper, a separate decision model, or Jev with a TypeSafe API key and optional routing guidance. Automatic selection stays pinned through errors, retries and background continuations until the next user message
- **A companion that talks back.** necli doesn't stay silent: short first-person phrases in the empty input field, reactions to long idle periods, and `/poke` — a question outside the dialogue history. Set `mascot.enabled = false` in `ui.toml` if you prefer quiet
- **Native `.docx` and `.pptx` engines.** Create, edit, and analyze real Word and PowerPoint documents: styles and tables, headers and footers, footnotes, formulas, slide rendering.
- **Plugins** — `/plugin` opens immediately even during an active agent turn. Plugin instructions enter the sequential agent queue. It installs local or Git-hosted Claude-style packages and skill bundles, separates installed plugins and marketplaces into searchable arrow-switched tabs with source labels and add actions, browses marketplace plugin descriptions, repository links and explicit installation, shows animated operation progress, and manages enablement, updates and removal. Space toggles the selected installed plugin, while Enter opens its actions. Packages contribute namespaced skills, Markdown commands, agent instructions, supported hooks and stdio MCP servers
- **Agent plumbing** — bounded delegation in agent mode and phased swarm workflows with explicit dependencies, acceptance criteria, and direct read, search and shell access. The main agent can launch scouts for independent research. Scout tools remain available throughout the task without a cumulative call cap. Identical calls are rejected, and wall-clock and context budgets still apply. Workers have no research-call limit. Only scouts receive research-progress reminders to return findings. Scout, implement and verify receive final-answer correction reminders until their role contract is satisfied, without a formatting retry limit. Merge has no required report format. Implement starts directly without an automatic scout. The main agent schedules verify explicitly when independent review is needed and decides how to handle its findings. Implement has no automatic verification or repair loop. Worker rows explicitly show running or waiting states. Tasks always specify `model` and `provider`, using `"default"` for both to select role settings or two concrete IDs to override them. Scout, implement and verify use the helper route by default, while automatic merge uses the main model. Up to 100 tasks, optional Git-worktree isolation, independent integration review, custom skills, MCP and LSP
- **Shared Telegram bot pool.** Instances on the same machine with a shared `NECLI_HOME` claim different free bots automatically. `/tg` shows live ownership and lets an idle instance switch to another free bot
- **Telegram interaction.** Each connection discards pending updates received while the bridge was offline. Assistant text and completion-tool answer previews are displayed as they stream, including for terminal-queued turns, while silent mode keeps the task card live and lets you choose whether to receive tool results alongside the final answer. The task status message starts with the first 200 characters of the user task, is pinned in both modes when Telegram permits it and continues updating through background waits and resumptions. Send text, photos, or any file supported by `read` (including source code, SVG, PDF, and DOCX). Files and photos can have a caption. File contents are attached after the caption, and raster files are sent as images. When Telegram can deliver a queue notice, it includes an inline Cancel button that removes only that message. A notice failure does not discard the task. `/start` opens controls, `/plan` shows the active plan, and the Sessions button in the bottom row opens the workspace catalog with title and date filters, shared pins, session statistics, and a Continue action that replays up to five task cards and final answers. Replayed task previews use the live status layout with token counters and separately numbered tool invocations. Removing routers, provider models or credentials requires confirmation
- **Files from the agent in Telegram.** Ask the agent from the terminal or the Telegram chat to send a file or show an image as a photo. With the bot connected, it can upload files it can read from any folder to the authorized chat without a separate confirmation. Files are sent as documents by default to preserve the original. Ask for multiple images as photos to receive them in Telegram albums
- **Telegram polls and approvals.** Tasks started in the chat show polls and requested tool confirmations there, even in silent mode. Tasks started in the terminal keep their terminal prompts
- **Provider usage in Telegram.** Task cards show the remaining ChatGPT OAuth quota or the configured balance on a separate line. The value refreshes during the turn and is saved with the final card for history replay
- **Remote control from Telegram.** The `control` button in the Telegram chat turns the bridge into a remote desktop for an X11 machine: full screenshots, single left/right clicks or two left clicks 500 ms apart on a point you mark on the screenshot, and typing text or key combinations like `ctrl+alt+t`. Everything runs over in-memory buffers, so no screenshots or photos are written to disk.
- **Headless mode.** `run` reads a prompt from stdin and writes the answer to stdout — ready for pipes, cron, and CI
- **HTTP server.** `serve` exposes isolated one-shot agent runs over JSON or SSE, with optional Bearer authentication
- **Localization and themes.** The interface is available in English and Russian and ships the signature **necli** palette in dark and light variants: ink or paper surfaces, mint accents, coordinated Markdown and syntax highlighting, and readable secondary text. Appearance is configured in `ui.toml`, with a single parent file in `extend`, a `variant` key for dark or light, and section-based overrides for palettes, menu icons, panel borders, spacing, animation, and text styles. `/ui` discovers built-in themes and user TOML themes in `NECLI_HOME/themes` (`.data/themes` by default), previews sample blocks and the terminal background while navigating, cycles the highlighted theme's dark and light variants with space (dark always first), applies the selected variant without restarting, and controls notifications, full blocks, and diff layout. On terminals that answer the background-color query, the shell applies the theme's `bg_output` color and restores the original background when it exits. Terminals that do not respond are left unchanged. Appearance stays cached throughout a response. Manual TOML edits are picked up on the next message or slash command, while changes made through `/ui` apply immediately

<img src="docs/img/1.png" width="800"/>
<img src="docs/img/2.png" width="800"/>
<img src="docs/img/3.png" width="800"/>
<img src="docs/img/4.png" width="800"/>

The project does not store API keys in its source code. Runtime state, sessions, provider configuration, and uploaded files are stored in `.data/` by default, which is excluded from Git. Set the `NECLI_HOME` environment variable to keep user data in a different location.

## Requirements

| Component | Requirement |
|---|---|
| Python | **3.10+** |
| Environment manager | [uv](https://docs.astral.sh/uv/) |
| LLM authentication | Browser sign-in with ChatGPT or an API key for a compatible provider |
| Operating system | Linux, macOS, or Windows 10+. On Windows use Windows Terminal and PowerShell. The file descriptor limit is raised only on Unix |

Windows foreground/background shell commands and command hooks use PowerShell with UTF-8 input/output; owned processes are assigned to a Windows Job Object before execution, and cancellation/timeout cleanup targets the owned process tree. Native utilities that ignore the configured encoding need their own UTF-8 option. `run` waits for its runtime process and preserves its exit status. Piped text and redirected output use UTF-8. Desktop input uses the native Windows API, and slide previews discover Windows system fonts. Windows focus notifications remain unavailable with prompt-toolkit's Win32 input backend. For deep worktree paths, enable Windows long paths and use a long-path-aware Python executable. File symlinks require Developer Mode or symlink privilege. MCP/LSP server commands must be valid executables on the host

## Installation

Install `uv`, then create a synchronized environment from the committed `uv.lock`:

```bash
pip install uv
uv sync
```

Install the development extras to run the linter and test suite:

```bash
uv sync --extra dev
```

After synchronization, run the installed CLI with `uv run necli` or the package entry point with `uv run python -m necli`

## First Run

The theme-aware welcome panel shows a block-letter logo, the installed version, the active model and provider, the working directory, integration status, and keyboard tips. Wide terminals use content-sized columns with a continuous divider, five spaces after the longest left-column line and two spaces after the longest right-column line. Narrow terminals stack the content

Onboarding helps you pick a provider preset or sign in to ChatGPT through the browser. Providers, keys, models, and routers are configured later through the built-in `/api` and `/models` menus, so secrets never need to be passed as command-line arguments. ChatGPT OAuth uses a fixed built-in model list: `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`, and `gpt-6.2-astra`. Catalog refresh does not require a network request for these accounts. Use the ChatGPT sign-in action in `/api` again to add more accounts. Each account is saved separately, labeled by email, and appears as its own provider in `/models`. The refresh action at the bottom of `/models` updates all configured API catalogs, including ChatGPT OAuth, concurrently, with add-only or replace modes, a 5-second discovery deadline per provider, and per-provider results

```bash
uv run necli cli
```

Main options for the interactive command:

| Option | Purpose |
|---|---|
| `--api`, `-A` | Temporarily select a provider for this run. |
| `--model`, `-m` | Specify a model ID or display name. |
| `--workdir`, `-w` | Set the agent's working directory. |
| `--resume`, `-r` | Resume a session by its ID or ID prefix. |

In `/git`, Ctrl+B hides or shows the left file tree. When hidden, the selected file's diff uses the full available width. Diffs follow the inline or side-by-side mode selected in `/ui`, falling back to inline when the diff pane is narrower than 72 columns. Side-by-side wraps long lines in full and pads the shorter side so the next source-line pair starts at the same screen row. Each side shows its own file line numbers, with blank number gutters on continuation rows

Shell commands run from `--workdir`; any inherited virtual environment is cleared, then a local `.venv` or `venv` is activated automatically for child processes. If a user-initiated turn takes longer than a minute while you are in another window, you get a desktop notification when it finishes (toggle with Enter on the Notifications row in `/ui`). User-interrupted turns, waiting for background commands or subagents, and automatic background continuations do not trigger desktop notifications. The `/tools`, `/skills`, and `/sessions` lists and the first screens of `/permissions` and `/api` open full-height searchable terminal catalogs styled like `/models`. In `/api`, ChatGPT sign-in and provider creation share a bottom action section below the provider list. The synthetic `routers` provider is excluded from this catalog. Manage routers through `/models`. Nested credentials, model management, and format selection use the compact settings frame. Provider rows have separate Base URL, Keys, Models, and Balance columns, with subscription limits in the balance column for OAuth accounts and an active-provider marker. Opening an account uses cached limits immediately instead of waiting for a network refresh. Sign-in and add-provider actions remain separate. Search includes provider names and URLs, and account limits update without resetting navigation. In `/tools`, Enter toggles the selected tool directly. In `/ui`, the notifications and diff-layout rows show their current values and toggle between their two values with Enter without opening submenus. Both levels of full-block selection use the same compact framed style. Enter immediately toggles and saves each block without Space or a separate confirmation. Router menus use the compact `/mentor` frame at every selection level. The first screens of `/tg`, `/insights`, `/prompts`, `/helpers`, `/lsp`, `/mcp`, `/lang`, `/ui`, `/agents`, and `/autoprune` share the compact `/mentor` frame with content-sized widths, consecutive label-and-value rows without per-item explanations, and wrapping for long names and values while preserving search, actions, and nested editors. In `/lsp` and `/mcp`, Enter toggles each server directly, Space marks servers for the bottom **Delete selected** action, and dividers separate server rows from management actions without extra blank lines. LSP auto-diagnostics, stop-all, and deletion share one section. MCP addition and deletion share one section without a reconnect-all button. All row labels use the same indentation. Round icons indicate enabled/disabled state without on/off text or square checkboxes. Space marks servers for deletion with a right-aligned checkmark. The `/stats` turns tab lists only actual user messages. Runtime events do not create turns, and usage from background continuations stays attributed to the preceding user turn. Everyday workflows are covered by slash commands: `/git` for paginated change review, selective commit/stash, and commit history; `/mentor` to toggle mentor mode, clear the current task, or edit always-on instructions — the selected model reviews every completed task and reports defects back to the agent; `/compress`, `/stats`, `/models`, `/api`, `/helpers`, `/params`, `/prompts`, `/mcp`, `/lsp`, `/ui`, `/lang`, `/insights`, and more — see [DOCS.md](DOCS.md) for the full list.

The tool availability menus in the terminal and Telegram list only tools that can be enabled or disabled. Always-enabled tools such as `finish` are not listed

Start terminal input with `!` to execute the entire remaining text as a shell command, for example `!pwd` or `!git status --short | sort`. Spaces, quotes, pipes, `&&`, `&`, redirections, and multiline input retain their shell meaning. Submission starts the command immediately, even while the agent is busy. Commands use the current workspace and its local virtual environment, run in separate processes, and do not persist directory or environment changes between submissions. Select the task row and press Enter to open its live output menu or Ctrl+X to stop it. Completed output and errors appear as a shell block. Commands stay in input history but are not sent to the model or mirrored to Telegram. A bare `!` does nothing. Direct commands are user actions and do not pass through model-tool permissions

Use `/keybinds` or the Keyboard shortcuts entry in `/ui` to customize main-input shortcuts, including submission, multiline input, mode switching, clipboard actions, interruption, and cursor editing. Changes apply immediately and persist in `config.json` under `keybinds`. Enter a shortcut such as `ctrl+j`, `alt+enter`, or `f2`. Empty input restores the action's default, `off` disables it, and the reset action restores all defaults after confirmation. Conflicts are rejected. Menu navigation and Escape remain unchanged

Use `/statusline` to choose the information shown above the input field: provider, model, balance or subscription limits, message count, main-agent and subagent tokens and costs, context usage, Git, and the queue summary. Enter toggles and immediately saves each choice under `[statusline]` in `ui.toml`. A fictional status preview stays visible above the menu and updates after every toggle. Every enabled section has sample data even in an empty session, and the preview wraps instead of hiding sections on narrow terminals. Real session data remains unchanged outside the menu. Preferences persist between runs. The ten context-bar segments activate at 0%, 5%, 10%, 15%, 30%, 50%, 65%, 80%, 90%, and 100% usage. The first segment is visible even at zero usage, and five segments are filled at 30%. All filled segments share a green-to-yellow-to-red color based on the filled fraction of the bar. Five of ten filled segments are yellow, and all ten are red. The color stays unchanged between segment thresholds. The master switch hides all status-line information without resetting individual choices. Notices and queue controls remain available

Session progress is saved during execution, not only when a task finishes. Main-agent messages and tool checkpoints are synchronized immediately, and changing streamed answers are checkpointed every ten seconds. Subagent tool activity and token usage stay live in memory and are synchronized in batches of ten records per session, with any remainder saved at run completion. A crash can lose the pending batch, but recovery does not automatically rerun tools whose outcome is unknown. Subagent activity is available to exports and statistics without entering the main conversation. After a successful compression save, archived message payloads are unloaded from memory and read from immutable session-owned files on demand. Completed subagent logs are written on a worker thread and published together in a single journal checkpoint without rewriting the session history. Archived details are read on demand

The `/sessions` catalog supports fuzzy search by session title, grouping by pinned status and activity date, and cumulative token totals. Use Ctrl+A to show other projects, Ctrl+P to pin, Ctrl+R to rename, and Ctrl+D twice to delete

When restoring a large history through `--resume` or `/sessions`, choose full terminal replay, a recent tail with an approximate one-million-character budget, or no history display to continue in a clean terminal. The choice appears before loading messages or preparing model context, using file sizes rather than reading history contents. The tail boundary is calculated only after selecting the tail. The tail is selected by default, including on Esc or Ctrl+C. Messages remain whole and tool-call boundaries can extend the budget. Ctrl+O replays the newest whole blocks up to 100,000 rendered characters in compact mode or 500,000 in expanded mode by default. Hidden tool output and ANSI sequences do not count. The newest visible block stays whole even if it exceeds the budget. Slash-command results are shown only when the command runs. This only limits terminal output, not the saved archive or model context. Optimized sessions load a compact history manifest and active messages without first materializing archived payloads. Older JSON sessions migrate safely on their first successful save

The read-only `search_sessions` tool finds literal text in user and assistant messages across past saved sessions from all projects, including archived messages after compression. Optional `date_from` and `date_to` use inclusive local message dates in `YYYY-MM-DD` format. Results are newest first, exclude the active session, and include excerpts and archive paths for further reading. The first search builds a local index, subsequent searches refresh only changed archives, and the terminal heading shows the query in parentheses

Full history, tool results, exports, search and independent branches remain available after unloading. Archive publication completes before live data is released, and interrupted saves retain recoverable history. Storage details and measured memory comparisons are in [the archive report](docs/archive-memory.md)

During long terminal-backed tasks, the agent can call `compress_history(text=...)` between major work stages and continue automatically. The agent writes its own continuation context, which is saved directly without a separate model request. It preserves the full session archive and displays the saved summary. Manual `/compress` and automatic context-safety compression still generate summaries through a model. During that generation, press Ctrl+C once for confirmation and again to cancel compression without changing history or stopping the main task. All compression paths include the complete active plan with step statuses in the saved summary, preserve its `.plan.md` file, and keep its live terminal panel available

## Documents: DOCX and PPTX

Both office formats are handled by built-in engines — the agent works with a document as a semantic structure (blocks, slides, shapes), not as a ZIP of XML. The `docx` and `pptx` tools are available to the model alongside shell and files: just ask in the dialogue.

**DOCX.** Creation from scratch and surgical edits of existing files:

- headings, paragraphs with mixed formatting (rich runs), lists, tables, images, charts;
- sections, headers and footers, footnotes, comments, tracked changes;
- formulas from LaTeX: fractions, roots, matrices, limits, math alphabets — converted to native OMML; an unknown command raises a loud error instead of silently corrupting the document;
- edits are addressed by block IDs: only the referenced fragments change, while untouched parts of the package are preserved losslessly — the document is never rebuilt from scratch;
- structure and metadata inspection without loading the whole file; document themes, watermarks, and protection.

**PPTX.** Create decks from scratch or edit existing ones, including third-party templates:

- slides, text, shapes, pictures, and tables; layout and style changes without rebuilding the file;
- SVG/PNG previews and a JSON render tree for visual inspection, not pixel-identical Office rendering;
- untouched package parts are preserved where possible, while unsupported features may not render or survive edits to their containing elements;
- `validate` opens the package and checks for required core parts, not full OOXML integrity.

The `read` tool accepts explicitly supported extensions and filenames, as well as non-hidden files without an extension. Unknown formats return an error listing supported formats. DOCX and PPTX files are returned as a compact representation. For Jupyter notebooks (`.ipynb`, format v4), it returns cell sources in order under `Cell 1:`, `Cell 2:`, and so on, without outputs, metadata, or per-line prefixes. Its zero-based `offset` skips lines from the complete extracted content or sorted directory listing, and `limit` sets how many lines to return. The default offset is 0 and the limit is 1000. Output line numbers and displayed inclusive ranges start at 1. The compact terminal summary shows the actual inclusive line range read, rather than only its length. Subagent panels show every `read` and `grep` separately, with the file and line range for reads and `pattern -> path` for searches, without combining calls into scan blocks. Selected ranges reach main agents and subagents without character-based shortening, and CSV/TSV and Excel tables retain all rows before pagination. Excel reading supports `.xlsx` and `.xlsm`. `.xls` and `.xlsb` are not supported and must be converted to `.xlsx`

## Headless Mode and CI

The `run` command reads a prompt from stdin, writes the result to stdout, and returns an exit code. Use `--mode agent` (default) for bounded delegation or `--mode swarm` for phased workflows. Swarm starts the first worker alone and releases the others after its first complete model response to allow provider-side prompt-cache reuse, while preserving phase dependencies. Swarm main agents have the same tool access as agent mode, including direct file edits, shell commands, web access and integrations. Tool settings, availability and permissions still apply. Isolated swarm results are integrated and reviewed on a separate branch without changing your checkout. Git command filtering is a workflow restriction, not a sandbox against arbitrary shell scripts

```bash
printf 'Count the lines in the project Python files' \
  | uv run necli run --quiet --allow-all
```

When the turn finishes, the short mode prints a `✓ Worked 2m ⎿ 5⟳ · 12⚒︎ · ♻8.0K ↑4.0K ↓4.0K` summary to stderr (per-tool progress lines go there too), keeping stdout clean for the answer. Input counters show only new tokens, with cached input shown separately as `♻`. This applies across interfaces, exports and reports, including `input_tokens` in `--full-json`, which also provides `cache_read_tokens`. Use `--json` for machine-readable output, or `--full-json` for a full report (every model response and tool call with args and output, each event once). To run once against any OpenAI-compatible endpoint without configuring a provider, pass `--base-url`, `--model`, and `--key` (or set `NECLI_API_KEY`), nothing is written to config. `--key` alone overrides the key of the configured provider in memory. Interactive actions that require user input are unavailable in headless mode

## Telegram-Only Mode

Configure a provider and model, then add a bot token and authorized chat ID through `/tg` in the terminal. Stop the terminal instance if it holds the bot you want to use. With the same `NECLI_HOME`, run:

```bash
necli tg --workdir /path/to/project
```

The current directory is used when `--workdir` is omitted. The process claims a free bot and polls Telegram without a terminal UI, desktop control, or a listening HTTP port. It exits with an error if it cannot connect or no configured bot is free. The bot announces agent startup and graceful shutdown in the configured language. In the bot, open **Settings** for a plain-language guide to each section and instructions for getting started. The Compress button and `/compress` both require inline confirmation before compression is queued. See [DOCS.md](DOCS.md#132-telegram-commands-and-menus) for menu details

To add a provider in Telegram, open **Settings → Providers → Add**. Enter a name, choose the API format, and enter the base URL and API key. You can skip the key if the endpoint doesn't require one. After saving, the bot sends the provider menu in a new message and quietly fetches the provider’s catalog in the background. If the request succeeds, the models appear in the model list

## HTTP Server

```bash
uv run necli serve --port 8080 --workdir /path/to/project
curl http://127.0.0.1:8080/health
curl http://127.0.0.1:8080/run \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Review this project"}'
curl -N http://127.0.0.1:8080/run \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Explain this project","stream":true}'
```

The server uses your configured provider, or accepts `--base-url`, `--model`, and `--key` for an ephemeral provider. Each request has its own conversation, permissions, and runtime. Requests do not resume previous conversations. SSE publishes `chunk`, `response`, `tool`, and a final `result` or `error` event

The default bind address is `127.0.0.1`, and each run has a 300-second timeout. Use `--token` or `NECLI_SERVE_TOKEN` to require `Authorization: Bearer TOKEN` on `/run`. A token is mandatory when `--host` is not `127.0.0.1` or `localhost`. `/health` remains public. Tools requiring confirmation are denied unless allowed by configured rules or `--allow-all`. No extra server dependencies are required. See `serve --help` and [DOCS.md](DOCS.md#34-http-server) for the protocol

## Documentation

Version 3.0 organizes `src/necli` into domain contracts (`core`), workflows (`application`), concrete adapters (`infrastructure`), frontends (`interfaces`), composition (`bootstrap`), and packaged content (`resources`)

Main agents can answer ordinary conversation with one text message if no tools were called in the current turn. After a tool call, they must end the turn with `finish`, optionally supplying a final answer with `text`. Subagents have no `finish` tool or built-in instructions about it. Their prompts are assembled independently without the main agent's instructions or project prompt. Only implement receives separate copies of the batching, outcome discipline, and verification rules. They complete with ordinary text. Scout, implement and verify reports are checked against their role contracts. Missing headings, malformed scout source entries and missing verifier acceptance IDs trigger reminders to continue working or return a corrected final answer, without a formatting retry limit or a formatting-only failure. Empty answers and plain text without the required report do not complete these workers, even after tool calls stop. Merge has no required report format. Independent cancellation, failures and resource budgets still apply. The main agent's completion text streams into the interactive terminal as an ordinary Markdown answer while `finish` arguments arrive, without a tool block or a contribution to the work-tool counter. The displayed text remains provisional until the complete call and stop hooks are checked. Plain text after a tool call triggers a continuation reminder. If the final answer was already given in the previous response, the reminder instructs the agent to call `finish` with no arguments (`{}`) to confirm it without displaying or saving it again. The provider schema keeps `text` optional with `strict: false`. Stop hooks still check the retained answer. To wait for background shell work, the agent calls `finish` with a waiting message and resumes when results arrive. Launching background subagents, including phased runs, automatically suspends the main agent in `waiting` status without another model request or `finish` call. A new user message wakes the main agent to respond without duplicating delegated work, then it returns to waiting for results. Messages already queued remain pending during waiting and resume in order after the task finishes. Background continuations bypass that backlog. Ctrl+C goes back or cancels in menus and editors, just like Esc. Outside overlays, it interrupts work without changing the input field. A second press cancels the current task and waits for cleanup without an automatic process exit. Further presses during cancellation cleanup are ignored and never force process exit. Ctrl+X cancels the selected task or subagent when a task row has focus. When an input field has focus, it cuts the entire field to the system clipboard and preserves it if copying fails. In task detail overlays, Ctrl+X immediately cancels the displayed subagent task even during tool execution or force-stops the displayed background command's process group without a termination grace period. Cancellation does not wake the main agent. The next user message sent to the model starts with one-time interruption markers identifying the cancelled commands and subagent workers

Headless `run` and `serve` compose their runtime without loading the interactive frontend or PDF/Excel backends until needed. Ordinary runs retain usage counters without collecting a full response/tool report. Use `--full-json` when that complete report is required. Raw API logging defaults to off in unattended modes to avoid buffering all stream events for diagnostics. Set `NECLI_LOG_API_RAW=1` to enable it explicitly

The `tasks` tool lets the agent inspect active background shell jobs and current-session subagent runs with phases, dependencies, models, timing, cancellation, token usage, tool calls, output, and results. Its output is passed to the model in full without tool-result truncation, preserving complete subagent responses. Pass `include_finished: true` to include retained completed work or `id` to inspect a specific job or run without waiting or consuming completion notifications. Use `action: "cancel"` with `id` to stop a shell job or all active workers in a subagent run. Add the public 1-based `worker_index` to stop only that worker. Cancellation uses the existing process and worker controls without waking the main agent. The terminal displays readable job, phase, and worker rows instead of raw JSON. Compact tool results retain their existing line limits and additionally stop at 1,000 visible characters per result, excluding ANSI styling and terminal line breaks. An expansion hint always shows the number of hidden lines outside that budget, combining omitted wrapped preview rows and lines already hidden by the per-tool limit. Set `limits.compact_preview_chars` in `ui.toml` to adjust it. Full results remain unchanged for the agent and expanded replay. Ctrl+O expands command output and worker details, including live reasoning, the active answer block and streamed tool previews before the response finishes. While streaming, shell commands and pending patch paths each stay on one line in both modes. Oversized live output shows its newest rendered rows while reserving space for input and active completions. Finished blocks remain complete in terminal scrollback

Architecture, agent loop, tool-call format, providers and routers, subagents, MCP/LSP, the Telegram bridge with streaming previews and buffered silent-mode delivery, and office document engines — see [DOCS.md](DOCS.md).

## License

This project is licensed under the [Apache License 2.0](LICENSE).
