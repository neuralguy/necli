# NeCLI guide

- [Installation and updates](#installation-and-updates)
- [Profiles and migration](#profiles-and-migration)
- [Interactive terminal](#interactive-terminal)
- [Providers and routing](#providers-and-routing)
- [Tools and permissions](#tools-and-permissions)
- [Agents and Rust workflows](#agents-and-rust-workflows)
- [Headless runs](#headless-runs)
- [HTTP API](#http-api)
- [Telegram](#telegram)
- [Development](#development)

## Installation and updates

Install the latest x86-64 release without Rust or administrator rights. Run the same command again to update after closing running instances. Each installer verifies the SHA-256 checksum and runs `--help` before replacing the executable.

**Linux (Bash or Zsh, glibc 2.35 or later)**

```sh
curl -fsSL https://raw.githubusercontent.com/neuralguy/necli/main/install.sh | sh && export PATH="$HOME/.local/bin:$PATH"
```

The executable goes to `~/.local/bin/necli`. The installer adds the directory to your shell startup file if missing. The final `export` makes it available in the current terminal.

**Windows (PowerShell)**

```powershell
irm https://raw.githubusercontent.com/neuralguy/necli/main/install.ps1 | iex
```

The installer adds `%LOCALAPPDATA%\Programs\NeCLI` to the current and user `Path`.

Start a session in your project directory with `necli cli`.

On Windows, use Windows Terminal for full-window theme previews in `/ui`. On exit, the background and cursor return to the terminal profile colors. In other Windows consoles, the theme background is limited to the interface area.

Installed Linux and Windows x86-64 executables check GitHub for a newer stable release in the background on every interactive startup. The check has a 20-second timeout and does not delay input or exit. The update prompt waits for an idle terminal. Choose Update now, Skip to be reminded at the next startup, or Skip until next version. Set `update_check_enabled` to `false` in `config.json` to disable checks.

After confirmation, the updater tries a Zstandard delta for the exact installed file. If unavailable or invalid, it downloads the full executable. It checks the size and SHA-256 against GitHub release metadata and runs `--help` before replacing the file. The installation directory must be writable. Restart the CLI to use the new version. Cargo build directories use Git updates instead.

### Build from source

Run the following commands from the directory containing `Cargo.lock`. Use a current stable Rust toolchain with Cargo and a working system linker. The first build downloads dependencies. Once they are cached, add `--offline` to prevent Cargo from accessing the network.

| Goal | Command |
| --- | --- |
| Install the executable on your PATH | `cargo install --locked --path crates/necli` |
| Run from the checkout | `cargo run --locked -- cli` |
| Build a debug executable | `cargo build --locked --bin necli` |
| Build an optimized executable | `cargo build --locked --release --bin necli` |
| Replace an installed copy after updating the source | `cargo install --locked --path crates/necli --force` |

Cargo normally installs to `~/.cargo/bin`. Local builds go to `target/debug` or `target/release`. Updating Git sources does not replace an already compiled executable. If a shell function runs `target/debug/necli`, rebuild the debug executable; installing a release copy elsewhere will not change what the function launches.

Run `necli --help` to list entry points and `necli <command> --help` for the options accepted by that command. All four entry points can work in a directory other than the one containing the executable.

## Profiles and migration

The **workspace** is the project the agent works on. The **profile** stores credentials, configuration and conversations. Changing `--workdir` changes the workspace, not the profile.

NeCLI selects the profile in this order:

1. A nonempty `NECLI_HOME` points directly to the profile directory.
2. A development executable running from the build tree uses `.data/` in the source checkout.
3. An installed executable uses `~/.necli/`.

Logs use `NECLI_LOG_DIR` when set. Otherwise development builds use `logs/` in the checkout, and installed builds use `logs/` under the profile. For a fully separate development session, override both paths:

```sh
NECLI_HOME="$HOME/.necli-dev" NECLI_LOG_DIR="$HOME/.necli-dev/logs" necli cli
```

| Profile path | Contents |
| --- | --- |
| `config.json` | Saved settings, model selection and interface preferences |
| `apis.json`, `chatgpt_auth.json` | Provider details and authentication state |
| `ui.toml`, `themes/` | Appearance overrides and custom themes |
| `sessions/sessions.sqlite3` | Conversations, recovery events, summaries, notes, session plans, pins, deduplicated payloads, usage statistics and search index |
| `sessions/<id>/` | Attachments, clipboard images and other session files |
| `agents/`, `skills/` | Agent presets and skills |
| `telegram/` | Telegram integration state |

Stop all clients using the profile before upgrading. On first access the client imports legacy session files and pins in a single transaction. The original files remain as a fallback copy and are not synchronized after import. Do not mix old and new clients. Search results expose a virtual `history.json` path for the `read` tool. Use `/export` for a standalone conversation. Back up the entire profile with clients stopped, including any SQLite WAL files and attachments.

Keep the profile and logs out of version control. An exported conversation can also contain file contents and tool output.

### Switching installations

1. In Bash or Zsh, run `type -a necli`. Check functions and aliases as well as executable paths. Start the Rust executable by its full path while testing the switch.
2. Stop the old client and back up its profile. To try existing data, point `NECLI_HOME` at a **copy** of the old profile, not the only copy. Do not overwrite an existing Rust profile.
3. Open `/api` and `/models`, check an existing conversation in `/sessions`, then try a new task. Check Telegram separately with the old bot process stopped.
4. Keep the chosen profile path consistent across terminal, scripts and services. A profile that looks empty after installation often means the client switched from `.data/` to `~/.necli/`.

Use `.rs` source files or native `.workflow` executables. Select each new file once to get its own ID. Historical runs are not rewritten. See [Agents and Rust workflows](#agents-and-rust-workflows).

## Interactive terminal

```sh
necli cli --workdir .
necli cli --resume SESSION_ID
necli cli --api PROVIDER --model MODEL_ID
```

Replace uppercase placeholders with your saved provider, model or session identifiers. On first launch, choose the language and theme.

### Interactive help

Open `/help` even before connecting a model. Select a section with **↑/↓** to preview it, then press **Enter** or use its number. Start typing a topic, command or shortcut to search from a list. **Tab** on the first screen opens the command reference directly.

Choose **1** to follow a timeout change from the first request to a test. Decline the sample edit and run the test, then go back and approve it once to compare outcomes. Choose **2** to explore the terminal and press **Tab** on the mode indicator. Use **←/→** to move between examples, **↑/↓** to select options and **Enter** to play or skip a demonstration. Practice uses sample data without sending prompts, editing files or granting permissions.

**3** demonstrates tasks such as attaching files, branching a conversation and compressing context. **4** explains settings. **5** lists commands, active input shortcuts and terms. Switch lists with **Tab**. **6** shows troubleshooting steps and checks local settings. Where supported, **T** explicitly requests the active provider’s model list without saving it. A catalog result does not verify chat access.

Press **/** to search from any example or browse commands with an empty query. **PgUp/PgDn** scrolls long pages. **Esc** stops playback or returns to the previous screen, including your search and selection. Links marked **↗** open real menus with the indicated key. Cancel a menu to return to the guide. Selecting a different model returns to the prompt to apply it.

### Working on a task

- Press **Tab** to cycle between Agent, Planning and Swarm. Planning is read-only. Agent can edit and test a change. Swarm coordinates work through workflows.
- Include `@path` in a prompt to add a file as context. Use `!command` to run a shell command directly.
- Use **Ctrl+C** to interrupt and **Ctrl+D** at an empty prompt to exit. Open `/keybinds` to change input shortcuts.
- `/plan` shows or hides the current task plan. It does not switch modes or change the steps.
- `/git` opens the file tree and diff viewer. Check selected files before committing, stashing or resetting changes.

### Conversations and context

`/new` saves the current conversation and starts a clean one. `/branch` creates an independent copy to explore another approach. `/sessions` searches titles; **Ctrl+A** switches project scope, **Ctrl+P** pins a session, **Ctrl+R** renames it and **Ctrl+D** twice deletes it. Startup cleanup removes sessions older than 14 days, except pinned sessions and the 100 most recent. Pin important sessions to keep them longer.

Native tool results sent to the model omit repeated arguments. For batched searches, pages, uploads and poll answers, numbers refer to the original input order starting at 1. The full tool output remains available in the execution record.

`/compress` summarizes earlier context for the model without replacing the complete saved history. `/autoprune` controls repeated reads, older tool results and automatic compression. When `compress_history` is available, the next model request at 100,000 active context tokens and each additional 50,000 carries a private reminder to finish the current task first and consider compression only if substantial work remains. `/copy 2` copies the last two assistant replies. `/export` copies the conversation as Markdown, including tool inputs and outputs. `/stats` shows usage and cost. `/stats 7` selects the last seven days in the history tab. Periods use rolling 24-hour windows. The first period query indexes older sessions. Subsequent queries reuse saved usage records and refresh sessions with pending changes. `/insights` generates a local HTML report.

### Infographics in replies

In `/ui`, **Infographics in replies** controls whether the terminal includes visualization instructions in the model prompt. It is on by default and changes take effect on the next request. Turning it off leaves saved reports and rendering intact. Ask for a chart, a comparison or a dependency diagram in the interactive terminal, or ask for a demo with sample data. The assistant can mix Markdown with standalone `necli-ui` fences. When enabled, the prompt tells the assistant to use infographics for data and to include diagrams whenever they help explain a process or relationship, even without an explicit request. Components appear without a surrounding card by default. A card can group related items when a border makes the group easier to distinguish. During streaming, completed components appear in a live preview. Each closed block is rendered independently. It takes no focus and runs no code. Sessions keep the original text so reopening a conversation lays it out again for the current theme and width. Copy and export preserve the markup. The same `/ui` setting applies when the Telegram bridge is running. Infographics render in the terminal. Telegram omits standalone `necli-ui` blocks from streamed and final replies. Use a `jsx` fence to display an example literally.

```necli-ui
<Title>Build times (seconds)</Title>
<Chart type="line" labels={["A","B","C","D"]} values={[48,33,36,12]}/>
<Progress label="Coverage" value={76} max={100}/>
```

Cards and grids fit their content. Vertically stacked components and grid rows have one blank line between them by default. Existing blank lines count toward this gap. Charts and progress bars stay compact on wide screens. To request a specific width in terminal columns, set `width={56}` on `Card`, `Chart` or `Progress`. The available space always takes precedence. In `ui.toml`, the `[infographic]` section controls `prompt_enabled`, `max_width`, `chart_width`, `bar_width` (the progress track), `chart_rows`, `column_gap`, `row_gap` (0–32 blank lines), `min_column` and `card_padding`.

Use double-quoted JSON strings or brace-wrapped JSON literals. No expressions, handlers or remote data. A block can contain several components. Use `title` for an optional heading. Unsupported tags, malformed syntax and incomplete reports fall back to code when the reply ends. Keep blocks within 64 KiB, 256 components and 13 levels including the root. Attribute strings are single-line and limited to 1024 bytes. Use up to 2048 samples, 256 matrix rows and 512 lines in a code component. Write tables and numbered lists in ordinary Markdown outside infographic blocks.

| Components | Content |
| --- | --- |
| `Card`, `Column`, `Row`, `Grid`, `Comparison` | Child components. `columns={2}` caps the number per row. Narrow layouts stack automatically. For comparisons use two child columns. A self-closing `Comparison` also accepts `left` and `right` arrays of `{label:"Name", value:1}` pairs |
| `Divider`, `Spacer` | Horizontal rule or empty row |
| `Title`, `Text`, `Caption`, `Highlight`, `Quote`, `Kbd` | Plain text body. `Kbd` also accepts `keys` |
| `Icon` | `name`: `check`, `error`, `info`, `warning`, `terminal`, `file`, `folder`, `git` |
| `Alert`, `Callout`, `Badge`, `Status` | Plain text and optional `type`: `info`, `success`, `warning`, `error` |
| `Metric`, `Stat`, `KeyValue`, `Progress` | `label`, `value` and optional `delta` for numbers or text. Progress takes numbers from zero to `max` (default 100). Set `type` to `info`, `success`, `warning` or `error` for a progress bar or metric delta |
| `Matrix` | `rows={[[1,2],[3,4]]}` with equally sized rows |
| `Tree` | Hierarchies including file trees. `items` accepts strings and `["parent",["child"]]` entries |
| `Timeline`, `Checklist`, `Gantt` | `items` array of `[time,text]`, `[boolean,text]` or `[task,start,end]` respectively. Use nonnegative elapsed times |
| `Flowchart`, `Sequence` | `edges` array of `[from,to]` or `[from,to,message]`. Use `Flowchart` for processes and dependencies. Complex graphs and narrow views show explicit directed links |
| `Chart` | `type`: `line`, `area`, `scatter` (evenly spaced samples), `bar`, `stacked-bar` (nonnegative), `histogram` (optional `bins`). Supply numeric `values`. Line, area and scatter plots automatically label the Y axis based on the value range and chart height. `stacked-bar` accepts a flat array of segments or a rectangular array with one row per bar on a shared scale. Optional `labels` match samples or grouped bar rows |
| `BarChart` | Short form of `Chart` with `type="bar"` |
| `Code`, `Diff`, `Log`, `Math` | Literal body. Optional `language` for syntax highlighting. Math takes a LaTeX fragment without delimiters |
| `TestReport` | Counts `passed`, `failed`, `skipped` and optional `failures` array of strings |

### Appearance

Use `/lang` for language, `/ui` for theme, notifications, block and patch display and reply infographics, and `/statusline` for provider, usage, context and Git indicators. Custom theme files go under `themes/` beside `ui.toml`. Local overrides survive theme switches. If the appearance configuration is invalid, the terminal keeps the last working theme or uses the bundled default at startup. After correcting the file, submit a message or command to reload it. The bundled `theme-design` skill can help create matching dark and light variants.

The terminal redraws on demand at up to 60 FPS by default. To change the limit, set `max_fps` to an integer from 1 to 240 under `[animation]` in `ui.toml`. This controls ordinary redraws and the Working animation, not input processing or the 100 ms progress preview timer.

## Providers and routing

Open `/api` to add an endpoint or sign in with ChatGPT. Enter a key if the endpoint requires one. NeCLI imports models when the provider exposes a catalog. Open `/models` to refresh it, select a model or define a router.

To reconnect an existing ChatGPT account without deleting its models or proxy settings, open `/api` → account → **Sign in again**. For both new and existing accounts, complete sign-in in your browser within 30 minutes. Press Esc or choose **Cancel sign-in** to return to the menu without replacing existing credentials.

Opening a connected ChatGPT OAuth account in `/api` checks how many limit resets are available. When the count is positive, select **Reset limits** and confirm to use one reset for that account. The default choice is **No**.

| Strategy | Behavior |
| --- | --- |
| Sequential | Start with the last working route and try alternatives on failure or a slow start. Set the number of passes and pause between passes. |
| Parallel | Send requests concurrently and use the first usable response. Several providers may bill the same prompt. |
| Automatic | Use a helper or decision model to choose a route based on the task and optional routing guidance. |

Use `/helpers` for auxiliary models and service keys, `/params` for generation settings, `/prompts` for instructions and `/proxy` for the global HTTP or SOCKS proxy. Telegram also uses the global proxy.

In the terminal, `/prompts` opens `$EDITOR` for prompt text after you enter a new name or choose Edit. The default is `nano` on Unix and `notepad` on Windows. Save and close the editor to apply changes. Closing an empty new draft cancels creation

## Tools and permissions

Use `/web` to set the search order and add, replace or remove API keys in the active profile. In Source order, select a source and choose Move up or Move down. Each move is saved immediately. The default order is Exa MCP (key optional), Tavily (skipped without a key), then free web parsers (Yandex and DuckDuckGo, then Bing and Yahoo). The next source receives the query only if the previous sources fail or return too few unique links. Exa uses https://mcp.exa.ai/mcp without separate `/mcp` setup. A saved Exa key is sent in the `x-api-key` header. Keyless access is rate-limited. Changing the order or keys takes effect on the next search.

`/tools` controls the tools available to the agent. `/permissions` manages decisions for actions such as file writes and shell commands. `/sandbox` limits accessible directories. Approving an action does not expand the directory list. The `read` tool and restricted shell can also read the current session’s attachments. Save edited copies in an allowed directory. Restricted shell execution requires Linux with Bubblewrap.

For recognized test reports, the agent's `shell` tool keeps pass, failure and skip counts and one line per failing case instead of caching the log. The process exit code remains available as execution metadata. Other commands keep their normal output and expansion behavior. Direct `!command` output is not summarized.

Terminal confirmations preview the proposed file content, replacements, shell command or other tool parameters. Use PgUp/PgDn to scroll and Tab to expand the preview or return to the choices. Expanded previews do not accept decisions. Overwrites compare against a snapshot of the existing regular UTF-8 file up to 1 MiB when available. Only a one-time approval is limited to the displayed call. Longer approvals cover all calls to that tool within the chosen scope.

For unattended use, configure narrow permissions in the same profile first. A server request cannot answer an interactive confirmation. `--allow-all` skips tool confirmations for the invocation; use it only in a workspace where that is intended.

| Integration | Setup and use |
| --- | --- |
| Language servers | Use `/lsp` to configure servers and automatic diagnostics. Install the relevant language server separately. |
| Model Context Protocol | Add or toggle servers in `/mcp`. If an HTTP server returns 404 for a request with a session ID, the client starts a new session and retries the request once. Check the command or endpoint if a tool remains unavailable. |
| Skills | Inspect `/skills`. The bundled document skills are `docx-mastery`, `pptx-mastery` and `pdf-mastery`. |
| Plugins | Use `/plugin` to manage local or Git plugins and marketplaces. Review the source before enabling a plugin. |

For document edits, specify the input, the exact section or slide, and a separate output path. For example: “In `report.docx`, update the totals in the second table, save as `revised.docx` and inspect the result.” For presentations, request a slide preview and validation before delivery. PPTX PDF export uses LibreOffice. Native document editing does not require an Office cloud service.

Use `read` for a quick PDF text view. The native `pdf` tool creates documents with selectable text and images, inspects metadata and forms, extracts text, ruled tables and images, exports structured JSON, writes PNG previews and checks page structure. It can merge documents, select or reorder pages, rotate them, add overlays and fill text fields or checkboxes. Page and image numbers start at 1. For example: “Save pages 4 and 2 of `report.pdf` in that order as `selection.pdf`, validate it and preview both pages.” Existing outputs require `overwrite:true`. Creation uses installed fonts. Reading and rendering PDF files do not require LibreOffice. Overlays are not redactions. OCR and arbitrary text replacement are not supported.

## Agents and Rust workflows

In Agent mode the main agent can delegate a bounded task to a subagent. `/agents` manages roles, tools, models and reasoning effort. Use `/mentor` for automatic review and correction rounds. The reviewer checks the requested result and implementation quality separately. A working change can still fail review for a demonstrated design flaw, ineffective tests or a violation of project rules. Each round includes your mentor instructions and rechecks the work against the original task.

In Swarm mode a Rust workflow can schedule tasks in parallel, pass structured results between phases and request verification before publication. A workflow supports up to 500 tasks, with up to 100 per phase across all calls. Up to 50 subagents run simultaneously by default. Set `subagent.max_concurrency` to a lower value to reduce parallelism. Save your workflow in `.necli/workflow/`, review it and ask the agent to run it in Swarm mode. A filename such as `review.rs` resolves to `.necli/workflow/review.rs`, never to a file in the project root.

Source workflows require `rustc` on an absolute PATH entry or an absolute `NECLI_RUSTC` path. A compatible prebuilt `.workflow` executable does not need the compiler.

Approval applies to the selected snapshot. Native workflow code runs with your OS permissions. Use isolated workspaces for implementations when you want to review the combined change before publication. Shared workspace edits are not rolled back automatically. Identical runs can reuse completed tasks; changing the workflow bytes starts a new cache generation.

In the CLI, an open workflow panel stays on screen after the run ends. Press **Esc** or **q** to return from worker details to the overview, then press again to close the panel.

In Telegram, the workflow overview shows the name, elapsed time and token totals for the whole run. Workers are grouped by phase with elapsed time, status and token counts. Select a worker by number for details.

See the [workflow SDK](../crates/necli-tools/src/workflow.rs) for task dependencies, result schemas, compilation and publication.

## Headless runs

`necli run` accepts a prompt as arguments, standard input or both. Configure the provider once in the terminal or supply settings for a single invocation.

If the agent calls `finish` while background work is pending, `run` waits for results and resumes the same conversation. The overall timeout includes this wait.

```sh
necli run --workdir . --timeout 120 "Explain the current test failures"
git diff --cached | necli run --json "Review this staged diff for regressions"
necli run --mode swarm --full-json "Run .necli/workflow/review.rs"
```

| Options | Effect |
| --- | --- |
| `-A`, `--api`; `-m`, `--model` | Select a provider and model for this run. |
| `--base-url`, `--key` | Use a temporary OpenAI-compatible endpoint and key. `NECLI_API_KEY` supplies a fallback key. |
| `--effort`, `--max_tokens` | Set reasoning effort and output limit. `default` effort and a limit of `0` use provider defaults. |
| `--mode agent` or `--mode swarm` | Choose single-agent delegation or workflows. |
| `-w`, `--workdir`; `--timeout` | Set the working directory and overall timeout in seconds. |
| `--json` | Emit a machine-readable result. Success includes `ok`, `text`, `model` and `workdir`; failures include `ok: false` and `error`. |
| `--full-json` | Include model responses and tool calls in the report. |
| `-q`, `--quiet` | Suppress successful output. |

## HTTP API

Start the server in a dedicated terminal with a configured provider:

```sh
necli serve --host 127.0.0.1 --port 8080 --workdir .
```

The default per-run timeout is 300 seconds. Set `--timeout` to change it. Set `NECLI_SERVE_TOKEN` or `--token` to require Bearer authentication. A token is mandatory outside loopback. When enabled, include `Authorization: Bearer <token>` in requests. The server token is distinct from the model provider key.

### Check availability

```sh
curl -sS http://127.0.0.1:8080/health
```

`GET /health` returns `{"ok":true}`. This checks the server, not provider credentials.

### Run a task

```sh
curl -sS http://127.0.0.1:8080/run \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"List the top-level files and explain the layout"}'
```

`POST /run` accepts a nonempty string `prompt` and an optional boolean `stream`. Other fields are rejected. Each request starts a new conversation, but all requests use the server's working directory. File changes can therefore be visible to subsequent requests.

### Stream events

```sh
curl -N http://127.0.0.1:8080/run \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Explain the build process","stream":true}'
```

Read server-sent events as `event:` and JSON `data:` lines separated by blank lines. Handle the final `result` or `error` event; opening the stream does not mean the task succeeded.

## Telegram

Open `/tg` in the terminal, add a bot token and authorize the intended chat IDs. Connect the bot to follow the current terminal session. In Telegram, send `/start` and choose **Control**, or send `/control` to view the screen and use the mouse and keyboard. In a private topic, `/menu` also opens the controls. Desktop control is available only while the bot is connected to the terminal.

A configured bot can also run without the terminal interface:

```sh
necli tg --workdir .
```

Standalone mode uses the saved provider and model. Processes sharing a bot pool should use the same `NECLI_HOME`. Each running instance claims a free bot; if none is free, the terminal can still run without one. Check for an existing connection before starting another instance.

Consecutive plain text messages from the same sender in the same topic are joined with line breaks into one request. Each message restarts the 500 ms wait, regardless of text length. Commands and button actions are handled separately.

Files sent as documents are saved in the receiving session's attachments directory and passed to the agent by path. Photos sent as photos are passed as images. Voice transcription requires Groq configuration. If delivery fails, check the chat ID, bot ownership and `/proxy` settings.

## Development

### Workspace and layers

The Cargo workspace builds one `necli` executable. The default package composes the services and exposes the library API. `necli-application` depends on `necli-core` but not on concrete adapters or frontends. Cargo enforces these package boundaries.

The terminal uses the Telegram bridge for remote control. Both frontends share presentation code and use the integration runtime in `necli-tools`. Provider adapters are independent of these frontends. Use `cargo tree --locked -p necli-terminal --depth 1` to inspect direct dependencies.

| Path | Responsibility |
| --- | --- |
| `Cargo.toml` | Virtual workspace, shared dependencies and build profiles |
| `crates/necli/Cargo.toml` | Application package and, in development checkouts, the `ported` integration test target |
| `crates/necli/src/main.rs`, `crates/necli/src/lib.rs` | Executable and library entry points |
| `crates/necli-core/` | Shared models, service contracts and wire formats, independent of the application |
| `crates/necli-application/` | Agent execution, permissions, sessions and workflow orchestration |
| `crates/necli-infra/` | Configuration, persistence, process and platform adapters, logging and model pricing |
| `crates/necli-providers/` | Model providers, authentication, discovery and routing |
| `crates/necli-documents/` | Office package processing, DOCX and PPTX editing, native PDF processing and document rendering |
| `crates/necli-tools/` | Tool implementations, execution, MCP/LSP runtime and standalone workflow SDK in `src/workflow.rs` |
| `crates/necli-resources/` | Prompts and embedded locales, UI assets, roles and skills from `src/bundle/` |
| `crates/necli-presentation/` | Shared localization, queues, session presentation and insights reports |
| `crates/necli-terminal/` | Terminal commands, menus, input and rendering |
| `crates/necli-telegram/` | Telegram frontend, bridge, transport and menus |
| `crates/necli/src/interfaces/headless/` | Headless runs and HTTP serving |
| `crates/necli/src/bootstrap/` | Service construction and wiring for each entry point |

### Adding a frontend

The terminal, Telegram, headless runs and HTTP API use the same agent engine. To add another frontend:

1. Add a frontend package under `crates/` that translates user input into application requests and renders the resulting events. Put shared presentation logic in `necli-presentation` rather than importing another frontend.
2. Reuse the application services for sessions, permissions and agent execution. Keep transport types and display decisions out of the engine. If a capability is missing, extend the relevant service contract rather than branching on the frontend in the agent loop.
3. Connect the adapter to concrete services in `crates/necli/src/bootstrap/`. Register new commands in `crates/necli/src/cli.rs` or `crates/necli/src/cli/`.

### Release automation

Release tests run only in GitHub Actions, with no local test run during release preparation or push. For pull requests and pushes to `main`, Actions runs the tests included in the checkout. The development-only `ported` integration suite is not part of the release checkout.

For a push, the package version must match the first changelog entry. Use a new version for each release. After the tests and both native x86-64 builds pass, Actions creates a GitHub Release tagged `v<version>` at the pushed commit with the changelog entry and both executables. Smaller verified patches from the previous release are hosted separately under the `update-deltas` prerelease. On Linux, run `chmod +x necli-linux-x86_64` after downloading.

### Checks

Run checks from the workspace root. The `ported` integration target is only available in the development checkout:

```sh
cargo fmt --all -- --check
cargo check --locked --workspace --all-targets
cargo check --locked -p necli-terminal
cargo test --locked -p necli-core
cargo test --locked -p necli-application --lib
cargo test --locked -p necli --test ported -- test_welcome_panel
cargo test --locked --workspace --all-targets
```

The filtered `ported` command is an example of a focused terminal check. Run the broader integration suite in an isolated development environment: it starts local processes, loopback servers and pseudo-terminals. Some ignored tests require external applications or paid APIs. Select those tests individually rather than enabling every ignored test.
