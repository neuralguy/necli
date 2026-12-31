# Changelog

All notable changes to this project are documented in this file. The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).


## [4.7.0] — 2026-12-31

### Added

- **NeCLI IDE 0.0.1 Beta** is a separate desktop download for Windows and Linux (x86_64). Open a project to edit files, chat with agents, review changes and use Git or the integrated terminal. Windows requires WebView2. Linux requires GTK 3, WebKitGTK 4.1 and libxdo. The CLI installer does not install the IDE
- `/params` offers persistent reasoning for GPT-6.3 Astra through ChatGPT
- Session exports include the full text of context summaries

### Changed

- Expanded the model catalogue and added cost estimates when exact pricing is unavailable
- Updated session and request statistics in the terminal and Telegram
- File reads show line numbers on the first returned line and multiples of ten

### Fixed

- Fixed streaming order, repeated responses, multiple selection and input handling in the terminal and headless runs
- Improved PDF layout and editing, DOCX validation and router cleanup after model or provider removal

## [4.6.0] — 2026-12-28

### Added

- **Minimal mode** in `/ui` shows short tool summaries instead of detailed output in the terminal

### Changed

- The terminal opens the system editor to create and edit prompts
- The agent receives more compact shell output, including test summaries and failure details
- Telegram replies omit terminal-only infographic blocks

### Fixed

- Text preceding a tool call appears without waiting for the tool to finish, and restored conversations show message times again
- Sandboxed sessions can read their own attachments
- The Telegram role switch displays the correct label and color

## [4.5.0] — 2026-12-24

### Added

- Terminal replies can now show charts, comparisons, timelines and diagrams as the answer streams in. Reopen a session and the visuals adapt to the current terminal width and theme
- **Infographics in replies** in `/ui` lets you turn off automatic suggestions to use visuals on the next request. Saved replies still display their charts and diagrams

### Changed

- The terminal now redraws on demand at up to 60 FPS by default. Set `max_fps` under `[animation]` in `ui.toml` to choose a limit from 1 to 240
- The [documentation site](https://neuralguy.github.io/necli/) now offers searchable guides in English, Russian, Spanish, French and Simplified Chinese

## [4.4.0] — 2026-12-23

### Added

- The native `pdf` tool and `pdf-mastery` skill let you create, inspect, edit, merge, split and preview PDFs. You can also fill forms, extract text, tables and images, and export structured JSON

### Fixed

- DOCX edits now respect inherited headers and footers across sections. Generated tables of contents include entries from document headings

## [4.3.0] — 2026-12-23

### Added

- In `/api`, choose **Sign in again** on an existing ChatGPT account to reconnect without losing its models or proxy settings

### Changed

- `/mentor` reviews the requested result and implementation quality separately. Each round uses your instructions and checks the work against the original task
- The Rust workspace now separates the agent engine, adapters, embedded resources and frontends into dedicated crates. The standalone workflow SDK lives at `crates/necli-tools/src/workflow.rs`

### Fixed

- ChatGPT browser sign-in no longer waits indefinitely. Press Esc to cancel or let the request expire after 30 minutes. Existing credentials stay in place until sign-in succeeds

## [4.2.0] — 2026-12-22

**Before upgrading**, close all clients that use the same profile and back up the entire profile. On first access, the new version imports existing sessions and pins into SQLite. The original files are not kept in sync. Do not use older clients with the same profile after migration.

### Added

- Terminal `/help` now includes searchable guides, an interactive terminal map, troubleshooting and practice tasks that need no model and make no changes to your files

### Changed

- Each profile stores session history, recovery events, notes and plans in one SQLite database with Zstandard compression and deduplicated payloads. Attachments stay in session folders
- `/stats` reuses indexed usage records for date ranges instead of rereading unchanged sessions
- Tool results sent to the model omit repeated arguments. The execution record retains the full output

### Fixed

- When an HTTP MCP server returns 404 for a request with a session ID, the client opens a new session and retries the request once within the original timeout

## [4.1.0] — 2026-12-21

### Added

- Connected ChatGPT OAuth accounts in `/api` show available limit resets and let you use one after confirmation
- Terminal permission prompts show scrollable previews of file changes, shell commands and other tool arguments
- Telegram users connected to a terminal session can open `/control` to view the desktop and use the mouse and keyboard

### Changed

- Installed builds check for updates in the background on every interactive startup and wait until the terminal is idle to prompt
- Telegram workflow summaries group workers by phase and show elapsed time, status and token counts
- `read` limits text output to 100,000 characters by default
- Context compression reminders start at 100,000 active tokens and repeat every 50,000 tokens

### Fixed

- Switching terminal themes no longer prints the conversation history again
- Telegram reports token and request counts per round and displays history compression in activity cards

## [4.0.2] — 2026-12-19

### Changed

- When `compress_history` is available, the model gets a reminder at 200,000 active context tokens and every 50,000 thereafter to finish the current task before considering compression
- Release tests run only in GitHub Actions, without local checks during release preparation or push

### Fixed

- `necli run` now waits for pending background work after `finish` and resumes the same conversation within the original timeout
- Mentor reviews now send the review messages to the selected provider
- Local MCP servers no longer print diagnostic output over the terminal interface
- Shell commands no longer inherit the client's own Cargo package and build paths when launched through Cargo

## [4.0.1] — 2026-12-18

### Added

- Installed Linux and Windows x86-64 builds can download a smaller update for the exact installed executable. If the patch is missing or invalid, the updater downloads the full executable

### Changed

- Installers and the built-in updater verify SHA-256 using GitHub release metadata instead of separate checksum files
- Telegram joins consecutive text messages from the same sender in the same topic into one request after 500 ms of silence. Commands and button actions stay separate

### Fixed

- Windows Terminal applies theme backgrounds and cursor colors during preview and restores profile colors on exit. Windows consoles with virtual terminal support use RGB colors even when `TERM` is unset

## [4.0.0] — 2026-12-18

### Added

- Native Linux and Windows x86-64 executables with [one-command installation and updates](https://neuralguy.github.io/necli/en/reference.html#installation-and-updates) and SHA-256 checksums
- `/web` lets you reorder search sources and manage Exa and Tavily keys

### Changed

- The client now runs as a single Rust executable without a Python runtime. Source builds use a Cargo workspace with `necli` and `necli-core`
- Swarm runs native Rust workflows. Port existing Python workflows before using them with this release
- Session history loads progressively. Terminal menus keep errors in the active menu, and balances and costs display two decimal places

### Fixed

- A double Ctrl+C cancels the active request without restarting it and losing the partial response
- The activity panel keeps the routed model visible between requests
- Sending a message during a subagent or workflow run keeps its activity row and worker statistics visible
- Replaying session history reads each user message once while preserving clipboard links
- Arrow key handling in the Windows console and workflow launch by filename

## [3.44.0] — 2026-12-16

### Added

- Native PowerPoint creation, editing, inspection and validation, with editable charts, tables, connectors, speaker notes, PNG and SVG previews, and PDF export through LibreOffice. The bundled `pptx-mastery` skill includes design guides and editable examples
- DOCX and PPTX tools can create files from JSON and export existing documents to JSON. Word editing now supports individual table cells, cell margins and spacing, and more chart options
- Telegram private topics keep sessions and controls separate in both the terminal bridge and standalone mode. Task cards show live worker activity and tool history, and let users export the session
- Telegram accepts prompt files in `.txt` format and can send local files by path. Attachments are stored with the session
- Swarm workflows support structured worker responses validated against JSON Schema and reuse of completed task results
- MCP tool search, the Copper Tide theme, configurable highlighting of changes within patch lines, and SubQ key management under `/helpers`

### Changed

- **Session retention:** startup cleanup removes sessions older than 14 days except pinned sessions and the 100 most recent. Pin older conversations with Ctrl+P in `/sessions` to keep them
- Sequential routers accept a single route and support configurable retry rounds and pauses. The default remains one pass
- `/api` lists OpenAI first and loads models automatically when a new provider exposes a model catalog
- Swarm delegates multi-part work to workers and returns the workflow's result directly to the coordinator
- Telegram uses rich task messages and the global proxy, reconnecting when the proxy changes

### Fixed

- Preserved system instructions in headless runs and isolated active settings across instances
- Fixed model switching during active work, router menu lockups and status display for signed-out ChatGPT accounts
- Fixed terminal stalls while saving compressed history, background command timers and the first-run theme preview
- Fixed Telegram session history, voice transcription, file previews and final replies when the agent completes without a `finish` call

### Removed

- Removed the `theme-check` command and the dedicated `jev` selector. Automatic routers can use a helper or a selected decision model

## [3.43.0] — 2026-11-30

### Added

- Cross-platform `install.py` bootstraps uv when needed, synchronizes locked dependencies, and installs the `necli` command on the user PATH
- Voice dictation in the terminal on Linux and Windows and transcription of Telegram voice messages share a Groq API key
- MCP servers can connect over Streamable HTTP with optional headers, in addition to stdio
- Theme design skill, the bundled Moss Paper and Observatory themes in dark and light variants, and `necli theme-check` for theme validation and SVG previews
- ChatGPT OAuth accounts support a dedicated proxy

### Changed

- First launch asks for language and theme. Provider and model setup is available afterward through `/api` and `/models`
- Telegram updates task status, retry notifications, plan previews, compression confirmations, and remote controls. Results from Telegram input are delivered at the end of the chat
- Workflow displays use scenario names, and referenced files are labeled as already included in model requests
- Refreshed the English and Russian README and kept development files out of the release tree
- Sequential model routers start each request with the last working route and cycle through the configured routes on failure. If no route is available after one pass, the router returns an error without retrying the circuit

### Fixed

- Improved DOCX saving and creation, table edits and compact reads, section handling, chart sizing, legends, and captions
- Improved rendering of matrices and multiline LaTeX expressions, and restored terminal background changes on Windows
- Fixed workflow results being lost on model switches, input while workflows are pending, and cancellation during mentor review
- Fixed provider rejections of nested tool schemas. Whitespace checks remain local, and external MCP tools no longer force strict mode
- Kept the terminal renderer unloaded in standalone Telegram and deferred importing the MCP SDK until a server connects
- Fixed a race that could lose automatic continuation while a completed background command was being published

### Removed

- Removed the native PPTX engine and PowerPoint tooling, and dropped PyInstaller builds

## [3.42.0] — 2026-11-25

### Added

- **Configurable filesystem isolation via `/sandbox`** lets agent tools access all folders, only the current workspace, or only explicitly allowed folders. The setting persists, applies to subagent tools, and cannot be overridden by tool permissions
- **Restricted shell execution** runs foreground and background commands through Bubblewrap on Linux without access to the host network. Commands fail rather than run unconfined if Bubblewrap is unavailable

## [3.41.0] — 2026-11-25

Version 3.41 adds a Python workflow to swarm mode and stabilizes workflow launching

### Added

- **A Python workflow in swarm mode** runs a code-oriented pipeline alongside the existing delegation contracts

### Fixed

- Fixed terminal startup breaking after the workflow was added
- Fixed workflow launch by id and comparison of acceptance criteria
- Fixed `/poke` failing before sending a request to the model
- Rejected subagent tool calls now stop the stream without reading the remaining output
- Fixed empty patch previews and added missing English and Russian workflow labels

## [3.40.0] — 2026-11-25

Version 3.40 turns Telegram into a two-way channel with outbound media and a simplified provider setup flow

### Added

- **Photo and file sending to Telegram**, including grouped photo albums
- **Sending to Telegram from the terminal session**, so a running terminal agent can push output to the chat

### Changed

- **Provider creation in Telegram was simplified**: the provider menu is sent right after a key is saved, models load silently, and the tools item has a shorter label

### Fixed

- Fixed double icons and the ordering of thoughts in Telegram messages
- Fixed missing spacing before the input hint

## [3.39.1] — 2026-11-25

Version 3.39.1 consolidates prompt structure, moves subagent result persistence off the critical path, and speeds up headless startup

### Changed

- **Formatting rules are consolidated in the base prompt** with a separate `response_structure` block restored
- **The subagent network timeout was raised to three minutes**, log records are grouped, and result saving moved to the background
- **`create` and `patch` block indentation was aligned** and their output settings moved into the theme
- **`Ctrl+O` limits are expressed in terminal output characters** instead of source length
- Python `run` startup is faster

### Fixed

- Fixed Python-version compatibility on Windows

## [3.39.0] — 2026-11-24

Version 3.39 lets Telegram deliver files into the session

### Added

- **File receiving in Telegram**, so attachments sent to the bot reach the agent

## [3.38.2] — 2026-11-24

Version 3.38.2 cleans up Telegram status output, subagent tool formatting, and the settings and test surface

### Added

- **Compression confirmation in Telegram** before history is compressed remotely

### Changed

- **Telegram status output was updated**, subagent `grep` output changed format, and the duplicated role label was removed from the bottom subagent panel
- **Non-disableable tools are hidden from settings**, so the toggle list only shows real choices
- The Python test suite was cleaned and outdated scenarios updated

### Fixed

- Fixed text input through Telegram on X11
- Fixed warnings produced by ambiguous `grep` patterns

### Removed

- Removed zero counters from the patch summary
- Removed cosmetic assertions from the Python tests

## [3.38.1] — 2026-11-24

Version 3.38.1 is a transport and rendering performance pass across model calls, background work, and live output

### Changed

- **HTTP connections are reused within a round** for both OpenAI-compatible and Anthropic transports
- **Background processes are waited on by signal instead of polling**, and background updates no longer assemble the full output
- **Schema selection and tool validation are faster**, as is live output handling in the terminal
- Subagent progress was moved into the journal

### Fixed

- Fixed patch line statistics
- Suppressed Telegram network retries

### Removed

- Removed dead code and merged duplicated helpers

## [3.38.0] — 2026-11-23

Version 3.38 drives interface and Markdown colors from theme roles

### Changed

- **Interface and Markdown colors are resolved through theme roles** instead of fixed values
- **The agent prompt gained a LaTeX formatting rule** for equations in responses

## [3.37.1] — 2026-11-23

Version 3.37.1 fixes Telegram interruption and delivery behavior

### Fixed

- Fixed duplicated messages when a turn is interrupted from Telegram
- Fixed message delivery and interaction handling

## [3.37.0] — 2026-11-23

Version 3.37 ships a standalone Telegram frontend with session browsing, task previews, and its own settings surface

### Added

- **Telegram can run standalone without the terminal interface**
- **Saved-session selection, search, and continuation** directly from Telegram
- **Task previews with limit and balance, plus session statistics**, kept as live previews in chat history
- **Silent-mode settings, a control menu, and hints** inside Telegram settings
- **Notifications when the agent starts and stops**
- A userbot session creation script

### Changed

- **Settings buttons were renamed** and skill-loading conditions clarified in the prompt

### Removed

- Removed the close button from the Telegram menu
- Removed the separate sessions command in favor of the session picker

## [3.36.1] — 2026-11-19

Version 3.36.1 strips redundant decoration from Telegram previews and patch results

### Changed

- **Telegram previews lost tool names, checkmarks, and dollar signs**, with arguments collected into quote lines and shorter tool details
- **Per-patch labels were simplified** and partial reads report a line count instead of a range
- **The mandatory `finish` rule moved into its own prompt block**

### Removed

- Removed changed-line counters from patch output

## [3.36.0] — 2026-11-19

Version 3.36 extends reading to notebooks and service units and adds double-click to remote control

### Added

- **Native Jupyter notebook reading** and reading of systemd service files
- **An explicit error for unknown formats in `read`** instead of a silent fallback
- **Double-click in Telegram desktop control**

### Changed

- Common subagent request blocks were moved to the front of the prompt

### Fixed

- Fixed input field rendering in a small terminal
- Removed interface blocking while compression output is printed
- Fixed prices for `sol` and `astra 6.2` in statistics
- Fixed new-chat statistics in Telegram

## [3.35.1] — 2026-11-18

Version 3.35.1 collapses live previews to one line and makes log directories identifiable

### Changed

- **Live command and patch previews collapsed into a single line**
- **Log directory names carry date and time**
- The ChatGPT OAuth model list was pinned

### Fixed

- Fixed colors and row selection in commit history
- Fixed column weight for the selected session
- Fixed live command and patch previews
- Fixed thoughts being concatenated in ChatGPT OAuth

### Removed

- Removed creation of empty logs

## [3.35.0] — 2026-11-16

Version 3.35 reworks read pagination, bounds replay history, and rebuilds the context indicator

### Added

- **Swarm warms the prompt cache with its first agent**, so later workers reuse the prefix

### Changed

- **`read` offset is zero-based**
- **`Ctrl+O` history is bounded to a 100k-token tail**
- **The status line context indicator was rebuilt** with tuned fill thresholds and color bound to the filled squares
- **Compression instructions moved into the tool description** without a role preamble
- The reflection prompt is printed to the static area
- The hidden-line counter is unified across compact output

## [3.34.1] — 2026-11-11

Version 3.34.1 fixes tool-schema compatibility with Claude and request handling for Anthropic

### Fixed

- **Claude tool schemas were corrected**: constraints, nullable enums, and unsupported structures no longer reach the API
- Fixed the cache setting not applying to the active dialog
- Fixed reasoning passthrough from Anthropic responses

### Removed

- Removed forced `strict` for Claude models
- Removed root-level conditionals from schemas sent to Claude
- Removed empty text blocks from Anthropic requests

## [3.34.0] — 2026-11-11

Version 3.34 restructures reflection and reworks the bundled theme palettes

### Changed

- **The reflection prompt became a structured variant** with explicit criteria for selecting notes
- **The `necli`, `mushoku-tensei`, and `re-zero` palettes were reworked**
- The theme guide in `DOCS.md` was rewritten

## [3.33.0] — 2026-11-10

Version 3.33 reformats tool output end to end so results are compact, grouped, and free of redundant metadata

### Changed

- **`grep` output is grouped by file** and `read` uses a new layout with the total line count in ranged headers
- **`patch_file` reports compactly per patch**, `web_search` is flat per result, and `web_fetch` is numbered per URL
- **Subagent messages use a compact format**
- **Plan updates show the whole plan** together with a description of what changed
- A bottom rule was added under compression text

### Fixed

- Fixed switching to the image helper after the first photo failure

### Removed

- Removed deletion of skill instructions during context cleanup
- Removed automatic line numbering from shell output
- Removed command echo from tool messages sent to the model

## [3.32.0] — 2026-11-09

Version 3.32 adds a file tree and side-by-side review to `/git` and turns polls into a card

### Added

- **File tree toggling with `Ctrl+B` in `/git`**
- **Side-by-side diff in `/git`**, controlled by a `/ui` setting
- **`poll` became a card with question switching**
- **`output_limit` results hint at appending large files through patches**

### Fixed

- Fixed line alignment in side-by-side view and restored full wrapping of long lines

### Removed

- Removed recent sessions from the welcome screen

## [3.31.0] — 2026-11-08

Version 3.31 lets the user run shell commands directly from the input field

### Added

- **Shell commands can be executed from the input field**, with their own menu and marker
- **The startup panel explains line breaks and command execution**

### Changed

- Spacing after manual shell commands and after sent messages was normalized, and the startup hint block was tightened

### Fixed

- Fixed opening the manual shell command menu

## [3.30.0] — 2026-11-07

Version 3.30 lets the agent supply compression context and marks interrupted work in the next message

### Added

- **History compression accepts context supplied by the agent**
- **Interrupted-task markers are attached to the next message**, so cancelled work is not silently lost

### Fixed

- Fixed a race when saving session history
- Fixed token accounting in the status line
- Fixed compression of history containing service events
- Fixed DOCX and PPTX saving and processing

### Removed

- Removed Git from the welcome screen

## [3.29.1] — 2026-11-07

Version 3.29.1 unifies runtime event delivery and reduces memory held by archived work

### Changed

- **Runtime event delivery and continuation notices were unified** behind one path
- **Archived history and finished subagents release their memory**, and headless modes use less memory
- Large-session display selection is faster
- The current task appears in the Telegram preview

### Fixed

- Fixed result identifier passing
- Fixed the background waiting icon
- Fixed handling of old messages when Telegram is enabled

### Removed

- Removed slash commands from `Ctrl+O` history

## [3.29.0] — 2026-11-06

Version 3.29 adds session checkpointing and control over how much history a restored session prints

### Added

- **Intermediate session saving and restoration**
- **A choice of output volume when restoring a large session**, and continuation without printing history at all
- **Compression can be cancelled with a double `Ctrl+C`**

### Changed

- Actions in the provider model menu were separated

### Fixed

- Fixed the plan display being lost after history compression

## [3.28.0] — 2026-11-06

Version 3.28 overhauls the Telegram transport around pinned live previews, silent-mode settings, and reliable delivery

### Added

- **Silent-mode settings with status pinning**, and pinned previews in every mode
- **Background command markers** in the chat
- **Cancellation of queued messages**
- Emoji prefixes on button labels

### Changed

- **The Telegram menu was reduced to two commands** and token display in previews changed

### Fixed

- Fixed status replies in silent mode
- Fixed screenshot delivery for remote control
- Fixed preview refresh after background work
- Fixed the streaming answer preview
- Fixed message loss when the send limit is hit
- Fixed the agent-busy indicator

### Removed

- Removed zero patch counters from previews
- Removed the dot and back button from the mode message
- Removed Telegram errors from startup statics

## [3.27.0] — 2026-11-05

Version 3.27 makes turn completion explicit in headless runs

### Changed

- **Headless `run` requires `finish`**, with three retries before giving up

### Fixed

- Fixed the stream hanging after a double `Ctrl+C`

## [3.26.2] — 2026-11-05

Version 3.26.2 is a provider, accounting, and runtime reliability pass

### Fixed

- Fixed OAuth account deletion from `/api`
- Fixed auto-retry of incomplete API streams
- Fixed tool input token counting and token counting in text containing special markers
- Fixed the live file-write preview disappearing
- Fixed incomplete terminal clearing on `Ctrl+O`
- Fixed an agent crash when displaying malformed patches
- Fixed log conflicts on parallel runs
- Fixed `run` continuation when the token limit is reached

### Changed

- Skill restrictions for subagents were clarified

## [3.26.1] — 2026-11-04

Version 3.26.1 fixes memory growth, plan persistence, and premature subagent completion

### Fixed

- Fixed compression of user input after `Ctrl+O`
- Fixed memory bloat during streaming
- Fixed plan loss when continuing a session
- Fixed an extra file walk and streaming text handling
- Fixed premature subagent completion

### Removed

- Removed stopping subagents for lack of progress

## [3.26.0] — 2026-11-04

Version 3.26 bounds delegation research and makes subagent tool reporting accurate

### Changed

- **Scout research and working-role exploration are bounded** instead of running open-ended
- **Malformed subagent output produces reminders** rather than hard errors
- **Scouts keep their tools**, and reading summaries carry the requested line range
- Subagent prompts were revised, and scout behavior was compared between the default model and glm-5.3

### Fixed

- Fixed text tool calls in subagents
- Fixed full read-range passthrough, the range shown in expanded blocks, and string range parsing
- Fixed `read` and `grep` rendering in the subagent panel

### Removed

- Removed automatic skill cleanup from context
- Removed truncation of subagent answers in `/tasks`

## [3.25.1] — 2026-11-03

Version 3.25.1 simplifies the subagent panel and makes stopping immediate

### Changed

- **The subagent panel was simplified** with second-based timers, and stopping is now instant
- Queue rendering, the phase panel, and subagent logs are faster

### Fixed

- Fixed subagent argument handling

### Removed

- Removed the total model-call timeout for subagents
- Removed the temporary React product-card demo added during this cycle

## [3.25.0] — 2026-11-02

Version 3.25 adds light theme variants and configurable keybindings

### Added

- **Light theme variants**, applied live while browsing, with a reworked dark/light theme structure
- **A keybinding configuration system**

### Fixed

- Fixed the photo helper and image persistence in history

## [3.24.0] — 2026-11-02

Version 3.24 introduces a server frontend

### Added

- **`serve` mode exposes an HTTP API with SSE**, so the agent can be driven without the terminal interface

## [3.23.0] — 2026-11-02

Version 3.23 makes the status line configurable with a live preview

### Added

- **Status line configuration through `statusline`**, with a live preview backed by sample data

### Changed

- The message marker was replaced with a monochrome dialog symbol

### Fixed

- Fixed adding and removing plan steps
- Fixed the external-change notice not resetting on `/new`
- Fixed queue sending while the run is waiting

## [3.22.2] — 2026-11-02

Version 3.22.2 refines the API catalog, command history counter, and Windows compatibility

### Added

- **A base URL column in the API catalog**
- **A counter when paging recent commands**, placed below the input field
- **Plugin toggling with Space**

### Changed

- **Compact tool output is limited by character count**
- Code background contrast was raised in the `necli` theme

### Fixed

- Fixed repeats after an upstream stream failure
- Fixed thoughts staying hidden after a new message
- Fixed the optional completion argument
- Fixed double indentation before lists
- Fixed a `set(list)` crash in the DOCX tool
- Fixed a stale `finish` preview reset event
- Fixed Windows compatibility issues found by audit

### Removed

- Removed the duplicate key count from the provider header
- Removed routers from the API provider list
- Removed the waiting sign from the terminal title

## [3.22.1] — 2026-11-01

Version 3.22.1 bounds redraw work and removes forced exits during cancellation

### Changed

- **Redraw of an unfinished answer is bounded**, finished blocks are not re-rendered, the console is reused, and the theme is cached for the duration of a response
- Streaming previews for file writes and other tools were accelerated

### Fixed

- Fixed the live-answer check during `Ctrl+O`
- Fixed text tool calls in subagents
- Fixed phase counter expectations in tests

### Removed

- Removed automatic exit on a long cancellation
- Removed the emergency exit on the third `Ctrl+C`

## [3.22.0] — 2026-11-01

Version 3.22 renders answers as a live stream with a bounded dynamic zone and stops rewriting model text

### Added

- **Live streaming answer rendering with tail truncation** of the dynamic zone and synchronized frames
- Separate streaming-simulation harnesses for `finish` and GLM responses

### Changed

- **`finish` text became optional**
- **Display cleanup is reduced to collapsing blank runs** and is synchronized with the persisted answer text

### Removed

- Removed proxy-marker stripping from model answers
- Removed think-block cleanup from model answers

## [3.21.0] — 2026-11-01

Version 3.21 adds task stopping and live-stream expansion, lifts swarm tool limits, and rebuilds the API catalog

### Added

- **Running tasks can be stopped through the `tasks` tool**
- **`Ctrl+O` expands the live stream**
- Columns in the API catalog

### Changed

- **Tool restrictions in swarm were lifted**
- **The API menu was rebuilt in the shared compact style** with a full provider list and merged connect actions
- The working icon in the terminal title changed

### Fixed

- Fixed duration display for running background tasks
- Fixed file attachment through `@`
- Fixed hidden-file substitution during path resolution
- Fixed the delay when opening a GPT account

### Removed

- Removed the static context-file caption
- Removed zero role counters from the subagent panel

## [3.20.1] — 2026-11-01

Version 3.20.1 restores photo handling, fixes SVG reading, and removes the experimental Rust engines

### Changed

- **Notifications are no longer emitted when the user interrupts work**
- Pinned models show their provider, and expanded thoughts are left-aligned
- Test cleanup and renaming was completed

### Fixed

- **Photo processing through the helper model was restored**
- Fixed an agent crash on damaged SVG and SVG being read as source code
- Fixed export dynamic-message colors
- Fixed cancelled background command display
- Fixed `Ctrl+O` during agent work
- Fixed plugin installation with unsupported hook events

### Removed

- **Removed the experimental Rust DOCX and PPTX engines** and their skills, which never replaced the Python implementations

## [3.20.0] — 2026-10-28

Version 3.20 returns to explicit verification and removes long-term memory

### Added

- The test suite is tracked in the repository again

### Changed

- **Explicit `verify` is back** as the way implementation work is reviewed

### Removed

- **Removed automatic verification of `implement` tasks**
- **Removed the long-term memory system**, its menu, tools, and tests
- Removed obsolete subagent checks
- Removed fake import assertions and cosmetic style checks from tests

## [3.19.1] — 2026-10-28

Version 3.19.1 finishes the menu unification across permissions, tools, skills, agents, interface, LSP, and MCP

### Changed

- **The tools catalog was expanded** and the skills menu now lists user skills only
- **The agents menu is localized**, pinned models stay in provider lists, and interface toggles moved to Enter without decorative stars
- **Command confirmations moved to the dynamic zone for three seconds**
- **LSP and MCP menus were rebuilt after the mentor layout**, and the memory menu after the sessions layout

### Fixed

- Fixed duplicate icons and action alignment in the permissions menu
- Fixed extra indentation when creating a skill
- Fixed MCP and LSP menu rendering and row alignment

### Removed

- Removed the settings menu from `/poke`
- Removed reconnecting all MCP servers
- Removed the duplicated LSP section

## [3.19.0] — 2026-10-28

Version 3.19 rebuilds the session catalog as a full-screen browser and reworks the mentor menu

### Added

- **A history check for `reflect`**

### Changed

- **The session catalog is full-screen** with column headers, the counter in the header, unlimited title width, and title-only search
- **Session deletion uses a dimmed confirmation** that no longer reopens the list
- **The mentor menu was reworked**

## [3.18.0] — 2026-10-28

Version 3.18 raises delegation throughput and adds tools to `/poke`

### Added

- **A dedicated `jev` selector for automatic model choice**
- **Tools for `/poke`**, with errors and retries shown in the interface

### Changed

- **Subagent parallelism raised to 30**
- **The mandatory scout before implementation was dropped**
- A Python/Rust差异 audit and full-migration plan was recorded

### Fixed

- Fixed the subagent call counter in the interface
- Fixed the model shown while waiting for subagents
- Fixed a hang after the automatic verification verdict
- Fixed provider selection for role models

## [3.17.1] — 2026-10-28

Version 3.17.1 pins automatic routing for the whole turn and preserves transport state

### Changed

- **The auto-router model is pinned for the entire agent turn**
- **The transport cache is preserved when the model switches**

### Fixed

- Fixed stream closing when a request is interrupted

## [3.17.0] — 2026-10-28

Version 3.17 adds pinned models, router subscription usage, and multiple ChatGPT accounts

### Added

- **A separate pinned-model group**
- **Subscription usage and remaining percentages for routers**, in the router menu and the status line
- **Multiple ChatGPT OAuth accounts**

### Changed

- **The router menu was unified** and tool toggling simplified
- `/export` includes a work summary
- Shell output rows are aligned and the status line is no longer bold

### Fixed

- Fixed subagent verification and the ordering of their states in the interface
- Fixed flicker when toggling tools

## [3.16.0] — 2026-10-27

Version 3.16 introduces automatic verification and complexity-based model routing

### Added

- **Automatic `verify` for implementation tasks**, with a reworked subagent schema and prompts
- **Automatic complexity-based model selection in routers**, re-evaluated per user message
- **Cost in `/export`**
- **The current model in every working-block status**
- `grep`, `read`, and `shell` for the swarm agent

### Changed

- The phase block display was improved and routers left the input header
- `AGENTS.md` records the commit-after-fix rule and is no longer tracked

### Fixed

- Fixed text ordering before tool calls and the extra blank line before the working block
- Fixed the router-selected model shown in the working block
- Fixed waiting-panel reset on session change

### Removed

- Removed the `deep-research` skill

## [3.15.1] — 2026-10-26

Version 3.15.1 stabilizes plugins, statistics, SVG reading, and Telegram delivery

### Changed

- The plugin menu, welcome panel, and stats menu were improved

### Fixed

- Fixed SVG reading
- Completed built-in tool catalog localization
- Fixed plugin management opening without waiting for the agent queue
- Resolved four confirmed audit defects
- Fixed empty statistics
- Fixed ChatGPT OAuth prices
- Fixed model selection in `/agents` roles
- Improved Telegram interaction safety and response delivery

## [3.15.0] — 2026-10-25

Version 3.15 adds session search and headless generation options

### Added

- **A session-search tool with a supporting index**
- **Headless `run` accepts `effort` and `max_tokens`**

### Changed

- Descriptions were added to `base.toml` and working-block spacing tightened
- Test files were adjusted and dropped from version control

### Fixed

- Fixed the search tool interface
- Fixed Git diff scroll position during loading

## [3.14.0] — 2026-10-25

Version 3.14 rebuilds every menu on one compact layout

### Changed

- **`/models`, API, memory, permissions, tools, mentor, params, and proxy share one compact presentation** with dynamically calculated panel widths
- **Back navigation preserves focus** on the selected item

### Fixed

- Fixed background fill on user messages

### Removed

- Removed passing model and provider identity to the agent

## [3.13.0] — 2026-10-23

Version 3.13 makes `necli` the single bundled theme and normalizes code and text presentation

### Added

- **The `necli` theme**
- **Live background-color switching** while browsing themes

### Changed

- **Syntax highlighting covers whole code blocks**, not only changed lines
- Tool argument color is less prominent, the thought block was restyled, and duplicate values were removed from `ui.toml`
- Spacing was normalized around user messages, thoughts, the working block, and table pipes

### Fixed

- Fixed the black background on inline code
- Fixed menu lag during commit

### Removed

- Removed all bundled themes except `necli`

## [3.12.0] — 2026-10-23

Version 3.12 restructures the delegation prompt and keeps the main agent interactive during subagent work

### Added

- **Git access for the `verify` role**
- **`Ctrl+D` clears the input**

### Changed

- **The main agent reacts to user messages while subagents are running**
- **The main prompt was renamed to `base`** and subagents no longer receive it in full
- **Input token counts no longer include cached tokens**
- Scouts are no longer asked to add verification

### Removed

- Removed the symbol before the provider name

## [3.11.0] — 2026-10-23

Version 3.11 adds a plugin system and per-task subagent generation settings

### Added

- **A plugin system**
- **A default model for subagents** and a per-task `effort` setting in `/agents`
- **A `code` parameter for the scout role**
- User theme scanning

### Changed

- **The theme screen was reworked**
- **`/tasks` renders like the live agent screen**
- Git output wraps long lines, `brief: null` is accepted, and subagent call errors surface in the interface
- The scout prompt targets complete logical blocks

### Fixed

- Fixed silent-mode toggling in Telegram
- Fixed CLI messages not being mirrored to Telegram
- Fixed thought rendering

## [3.10.0] — 2026-10-18

Version 3.10 exposes compression to the agent and moves expensive preparation out of rendering

### Added

- **A history-compression tool** the agent can call itself

### Changed

- **Git diff preparation moved out of rendering**, commit-message input is faster, and theme loading and long-input wrapping were accelerated
- **Task-archive preparation moved off the UI thread**
- Plain-text wrap calculation is faster with a bounded cache

### Fixed

- Fixed menu search and interface caches

## [3.9.0] — 2026-10-17

Version 3.9 adds experimental standalone Rust document engines alongside the Python implementations

### Added

- **A standalone Rust DOCX engine** with a Python-compatibility check suite and a dedicated skill
- **A standalone Rust PPTX engine** with compatibility checks against complex presentations and its own skill
- A staged plan for a full migration to Rust

### Changed

- **Compatibility coverage was expanded** for embedded formulas, handwritten annotations, line spacing, slide images and relationships, media handling, and package writing

### Fixed

- Subagent, mentor, and task-archive screens are faster
- Restored rounded frames on the phase navigation screen

## [3.8.1] — 2026-10-17

Version 3.8.1 is a rendering and history-restoration performance pass

### Changed

- **Dynamic output is cached within a single frame**, and base interface settings are no longer copied repeatedly
- **Markdown streaming and syntax-highlight caching were accelerated**
- **Long history restoration is asynchronous**

### Fixed

- Tightened the output-order check during history restoration

## [3.8.0] — 2026-10-17

Version 3.8 adds GPT reasoning modes and consolidates provider retries

### Added

- **GPT `pro` mode in `/params`**
- **GPT `fast` mode**

### Changed

- **Provider retries go through one mechanism instead of three**
- `read` and `grep` no longer show a streaming preview, and the mascot no longer imitates streaming

### Fixed

- Fixed Telegram photos not reaching model requests
- Fixed an interface rendering error

## [3.7.0] — 2026-10-17

Version 3.7 moves the entire interface into TOML themes and removes hardcoded presentation

### Changed

- **The interface is fully described by TOML theme files**, making custom themes straightforward
- **Hardcoded presentation values were removed from the source** across several cleanup passes
- **The `implement` role defaults to the helper model**
- **Autoprune compression is presented exactly like manual compression**
- **`Ctrl+X` acts by focus**, clearing input or stopping the focused task
- The Git menu swaps Enter and Space actions, and streaming tool animations were unified

### Fixed

- Fixed `/tools` executing without waiting for the agent queue
- Fixed empty lines in file-creation output
- Fixed thoughts disappearing from the interface

## [3.6.0] — 2026-10-16

Version 3.6 splits settings into dedicated commands and stabilizes Windows and Telegram

### Changed

- **`/settings` was split into dedicated commands**
- **`patch_file` smart range selection was improved**
- Tools appear immediately, and Insights generation uses a new report template
- **`Ctrl+C` no longer clears anything; `Ctrl+X` clears everything and copies it**

### Fixed

- Fixed Windows focus handling and Telegram polling on Windows
- Fixed general Telegram breakage and other Windows-specific defects
- Fixed the spinner on running tools and `grep`+`read` grouping
- Fixed the `expand` tool and LaTeX rendering
- Fixed duplicated tool animation
- Fixed `/prompts` not switching the active prompt

### Removed

- Removed the hash marker from long-paste recall

## [3.5.0] — 2026-10-13

Version 3.5 fixes context loss on session restore and adds live task tracking

### Added

- **The `tasks` tool** for tracking running agent work

### Fixed

- **Fixed two context-loss bugs on session restore**: a leading service system message blocked the main system prompt, including project instructions, role, and memory; and service messages before tool calls or results were dropped
- Fixed the `finish` block being rendered on session restore
- Fixed repeated tool calls
- Fixed the scout contract
- Fixed an HTML rendering bug
- Fixed background command display and background task crashes

### Removed

- Removed the `lsp_references` tool

## [3.4.0] — 2026-10-13

Version 3.4 streams completion text, removes `/commit`, and rebuilds cancellation and background presentation

### Added

- **Streaming of `finish` text**
- **Project sessions are listed first, with `Ctrl+A` showing all sessions**
- Syntax highlighting for `script` blocks in HTML

### Changed

- **Opening a session shows its plan immediately**
- **Compression uses up to three attempts**
- **`Ctrl+X` cancels only the focused task, does it instantly, and no longer wakes the agent**
- Deferred messages were restyled, autoprune notices left the static area, the subagent view is frameless, and the balance display is floored at zero

### Fixed

- Fixed subagent statistics display
- The agent no longer treats subagent edits as external file changes
- Fixed background task paging shifting the terminal
- Fixed notifications for subagents and background work
- Fixed a LaTeX error and Telegram bot polling
- Fixed `isolate` always running inside the necli directory
- Removed the duplicate label in `/git` and the extra working-block caption

### Removed

- Removed the `/commit` command

## [3.3.0] — 2026-10-12

Version 3.3 tightens the subagent turn contract and separates delegated work from the main transcript

### Added

- **A `provider` override in the subagent schema**
- **Subagent actions in `/export`**
- **Separate statistics for subagents**

### Changed

- **Calling subagents switches the run to waiting automatically**, and further tool execution in that turn is forbidden
- **The subagent block shows the task label instead of the prompt**, with a reworked layout and normalized tool blocks
- The compression prompt is more detailed, spinners were removed from subagent and command rows, and empty patches are not displayed
- Agent and subagent prompts were revised

### Fixed

- Fixed subagent calls leaking into the main log
- Fixed subagent schema incompatibility with ChatGPT OAuth
- Fixed photo paste

### Removed

- Removed the `main` and `helper` variants from the subagent schema
- Removed `finish` from subagents
- Removed the model list from the bundled subagents skill
- Removed automatic exit from Git after a commit

## [3.2.0] — 2026-10-12

Version 3.2 introduces explicit turn completion and cleans up tool block presentation

### Added

- **The `finish` tool** marks the end of a turn explicitly. It is hidden from the interface and is not required for single-message turns

### Changed

- **Tool blocks moved left**, and plan blocks left the static area
- **Selected blocks in compact mode render in full**
- Agent prompts were revised

### Fixed

- `/new` fully clears the terminal
- Fixed compression
- Fixed role storage

### Removed

- Removed the `search_image` tool

## [3.1.0] — 2026-10-11

Version 3.1 redesigns subagent delegation around distinct agent and swarm contracts, explicit acceptance criteria, automatic isolated integration, and independent review of the combined result

### Added

- **Mode-specific delegation contracts** provide one bounded task in agent mode and phased workflows in swarm mode. Headless runs accept `--mode agent|swarm`, and delegation requires loading the subagents skill for the current mode
- **Acceptance-driven workflows** require criteria for implementation tasks and a directly dependent verify task for every swarm implementation. Explicit dependencies automatically forward completed reports, while larger phases require a shared brief
- **Automatic integration workers** merge isolated implementation branches into separate dependency and final integration worktrees without changing the user's checkout. A distinct integration verifier reviews the combined code before publication
- **Cross-run integration handoff** resumes the latest published integration revision by default, supports an explicit restart from the checkout HEAD, and uses compare-and-swap publication to prevent concurrent runs from overwriting each other's handoff
- **Runtime change reports and recovery artifacts** provide changed-file line ranges to successors and preserve unfinished worktrees on cancellation or uncertain cleanup, with `recovery.json` and `RECOVERY.md` for manual recovery. Existing startup retention still applies to old run directories

### Changed

- **Built-in roles are now scout, implement and verify**, with merge reserved for automatic orchestration. Scout and verify default to the helper model, while implement and merge use the main model. An explicit `model:"main"` selects the current main model
- **Custom roles inherit a declared base contract** through `base: scout|implement|verify` in `AGENT.md` and are selected by name in the task's `role` field. Presets are snapshotted before execution, and optional output headings cannot remove mandatory verification sections
- **Phases are execution barriers, not implicit dependencies**. Global one-based `depends_on` indexes must reference earlier phases, and only explicit dependencies transfer results or implementation workspaces
- **Worker capabilities and final-answer contracts are enforced centrally**, with role-specific tools, bounded correction prompts for malformed final reports, and separate failed, error and skipped outcomes
- **Bundled delegation instructions, README, reference documentation and `/agents` help** now describe the redesigned roles, model routing, schemas, isolation and integration behavior

### Fixed

- Removed repeated structural argument validation from the task parser. Shared JSON Schema validation now owns types, required and unknown fields, nonblank text, dependency uniqueness and conditional brief/isolation requirements, while the parser retains runtime role and cross-task checks
- Restricted direct Git use to explicit merge-role command forms in the assigned integration worktree, rejecting history rewriting, autostash, unlisted options, alternate directories, shell chaining and expansion. This command filter is defense in depth, not a sandbox against arbitrary scripts
- Preserved existing worktree directories and branches when run identifiers collide, and avoided force-deleting unmerged stale branches during cleanup

## [3.0.0] — 2026-10-10

Version 3.0 migrates the runtime to Clean Architecture, adds persistent mentor review and Telegram desktop control, replaces the bundled ChatGPT model catalog with live discovery, and improves subagent observability, provider configuration, and session reliability

### Added

- **Persistent mentor mode through `/mentor`** replaces the acceptance-goal workflow with automatic review of each completed task by a selected model, editable always-on instructions, task reset, review history, and a configurable review-round limit. Failed reviews return concrete findings to the agent for another fixing round, mentor settings survive restarts, and the live review row highlights accepted results
- **Completed subagent history through `/tasks`** opens a full-screen paged viewer for archived runs in the current session, including complete model responses, tool arguments, and tool outputs
- **Complete session export through `/export`** copies a Markdown transcript to the clipboard, including messages, model and duration metadata, full token accounting, and tool inputs and outputs, without creating an export file
- **Per-provider streaming controls** are available in `/api` and Telegram provider cards alongside prompt-cache controls, allowing replies to be displayed as complete responses rather than streamed text
- **Explicit subagent providers and dependency-context control** add a `provider` override and `include_dependency_context`, so dependencies can order execution without automatically injecting completed task results into the next prompt
- **Telegram poll interaction** supports inline single-choice answers, multiple-choice toggles with confirmation, custom text answers, and automatic skipping of unanswered steps. Poll messages bypass silent-mode buffering
- **Telegram remote desktop control on X11** adds `/control` and a reply-keyboard workflow for screenshots, left/right clicks on a marked screenshot, text input, and key combinations. Images are processed in memory, stale marks are rejected, and Wayland is not supported

### Changed

- **The source tree now follows Clean Architecture under `src/necli`** with domain models and ports in `core`, workflows and services in `application`, concrete adapters in `infrastructure`, CLI/Telegram/headless presentation in `interfaces`, dependency composition in `bootstrap`, and packaged prompts, locales, skills, and presets in `resources`. The old top-level packages and `src/main.py` entry point were replaced by the package and console entry points
- **ChatGPT OAuth model discovery uses the authenticated live Codex catalog** instead of a hardcoded model list. Sign-in and refresh actions preserve server-provided names, priorities, and context limits, use zero API prices for subscription usage, remove stale models on replacement, repair unavailable defaults, and retain the saved catalog when discovery fails
- **API credentials refresh on every request**, so keys edited through the UI or externally in `apis.json` apply immediately without restarting or discarding conversation history
- **Statistics and context processing are faster** through cached pricing lookups, optimized history pruning, and token-count caching
- **Subagent logs display complete responses** and group consecutive completed `read`/`grep` calls, with corrected scrolling indicators in task overlays
- **Subagent execution uses shared runtime storage** instead of creating stray `.data` directories in workspaces and isolated worktrees. Subagent shell commands have a 300-second foreground timeout, and their instructions prohibit Git operations
- **Plan state is delivered only through `plan` tool results**, rather than being injected into user messages or later tool-result context
- **`patch_file` requires an exact, unique FIND match**, rejects absent or ambiguous matches, normalizes supplied line endings, preserves CRLF files, and refuses invalid UTF-8 instead of silently replacing bytes
- **Image search downloads exactly one image per call**, with `skip` selecting another result for the same query and clearer result labels
- **Terminal polls show an inactivity countdown** and skip unanswered steps after 30 seconds, while any user interaction dismisses the timer
- **`/new` clears the terminal as well as starting a fresh conversation**, and slash-command suggestions prioritize `/new`, `/models`, and `/api`
- **Telegram silent mode retains buffered events while background work is pending** and releases them only after the continuation finishes, with complete tool history and separate cache/input/output token counts
- **Telegram compression starts immediately with a progress placeholder**, and task status cards refresh with current activity rather than stale summaries
- **The Telegram reply keyboard hides after a selection** and places the silent-mode toggle first
- **Agent, mentor, and subagent instructions were revised** around focused delegation, verification, tool usage, and task completion, including updates to the bundled subagents skill
- **Repository ignore rules were updated** to ignore `pytest.ini` and stop ignoring `.prev_git` and `.claude` directories

### Fixed

- **Subagent usage is now fully counted in statistics.** `/stats` history (all-time and period) aggregates per-model subagent input, output, and cache-read tokens from archived runs; legacy sessions without per-model accounting fall back to their persisted run archives. Live sessions track per-model subagent usage, include its cost in `total_cost`, and the session tab shows a separate subagent cost line.
- Fixed subagent cache-token accounting in live totals, persisted sessions, status displays, and exported transcripts
- Fixed compression failures losing conversation history, and restored automatic continuation when background shell tasks or subagents finish during `/compress`
- Fixed mentor mode disabling itself after the first task, failed reviews not continuing the agent, and enable/disable actions closing the mentor menu
- Fixed malformed native tool-call JSON handling and escape repair so valid backslashes, Unicode escapes, quoted strings, and HTML content are preserved, while invalid arguments return actionable validation errors. Added diagnostics for streamed argument parsing
- Fixed provider SSE parsing for nullable fields and non-object events, including the initial empty-response failure with AnyModel
- Fixed optional empty `grep` filters being rejected by shared argument validation, and corrected compact grep output rendering
- Fixed Telegram truncating mirrored text, duplicating user messages in terminal scrollback, repeating plan/status symbols, and displaying tool arguments without proper formatting
- Fixed the background color of file-creation previews and clarified shell timeout results for the agent
- Fixed package installation after the source-tree migration by restoring the setuptools build backend, console script, package discovery, and bundled resource and Insights asset inclusion
- Updated the MCP dependency and client integration for SDK 2.x compatibility
- Fixed disabled Telegram loading aiogram during terminal and headless composition. Telegram frontend dependencies are now loaded only when the frontend is requested

### Removed

- Removed `/goal` and its acceptance-goal UI in favor of `/mentor`, and removed the mentor's separate BLOCKED verdict in favor of PASS/FAIL review outcomes
- Removed fuzzy and whitespace-approximate matching from `patch_file`
- Removed `promote_reasoning_fallback`, so provider reasoning is no longer promoted into the final answer when response content is empty
- Removed the bundled ChatGPT OAuth model catalog and its hardcoded model names, context sizes, and reference API prices

## [2.0.0] — 2026-09-17

Version 2.0 is a major internal and user-facing overhaul: the runtime now uses native function calling end to end, the terminal and Telegram interfaces share typed agent events, and the command, tool, prompt, session, and configuration layers have been reorganized around explicit ownership and smaller packages.

### Highlights

- **Native tool calling is now the only tool protocol.** The fenced `:::call` parser, settings, compatibility paths, and duplicated execution logic were removed; providers receive JSON schemas directly and tool results return as structured messages.
- **The application architecture was rebuilt around explicit run state.** `AgentRun`, `AgentRuntime`, `AgentTurn`, `ModelConversation`, typed `AgentEvent` dispatch, run-scoped result caches, and background supervisors replace much of the previous process-global orchestration, while terminal presentation moved from `agent/` into `ui/agent/`.
- **The terminal interface received a broad usability pass.** Tool output, reasoning, plans, background jobs, subagents, replay, menus, input, status, and queued-message presentation now use the persistent prompt-toolkit shell with consistent dynamic and static rendering.
- **Telegram is now a full remote frontend.** The bridge was split into dedicated transport, presenter, callback, provider, model, router, parameter, status, and background-view modules with localized menus and pinnable live-work cards.

### Added

- **Full-screen `/git` workflow.** Review staged, unstaged, and untracked files, select paths, page through syntax-highlighted diffs in 500-line increments, commit or stash selected changes, browse commit history and file trees, and choose between mixed and separately confirmed hard resets.
- **Terminal companion and `/poke`.** The optional mascot reacts through short first-person status phrases and input hints; `/poke [question]` asks an isolated side question without adding it to the main conversation history.
- **Startup update checks.** Git installations can fetch the default remote branch in the background and offer to fast-forward and run `uv sync`; checks are cached for six hours, skip dirty or divergent trees, and can be disabled in settings.
- **Transient provider settings for headless runs.** `run` accepts `--base-url`, `--model`, and `--key`, with `NECLI_API_KEY` as a fallback, so an OpenAI-compatible endpoint or temporary key can be used without modifying saved configuration.
- **Named model prompts.** `/settings` and Telegram can create, preview, select, edit, and delete multiple prompt files under `.data/prompts/`; the previous single `user_prompt.md` is migrated automatically.
- **Standalone Insights reports.** The new `insights` package loads bounded session transcripts, calculates local metrics, validates model analysis, and writes self-contained HTML reports; saved reports can be opened or deleted from `/settings`.
- **Packaged built-in resources.** Default skills and agent presets are included in the distribution under `src/_bundle`; built-in skills are read in place, while user skills remain editable under `.data/skills/user` and can override a bundled skill by canonical name.
- **Repository diagnostics scripts.** `scripts/diagnostic.py`, `diagnostic_project.py`, and `diagnostic_rules.py` provide standalone project and LSP-oriented checks outside the agent tool registry.
- **Broader file reading.** `read` now extracts Excel worksheets and PDF text and tables in addition to text, directories, images, CSV/TSV, DOCX, and PPTX, with consistent one-based pagination.
- **ChatGPT subscription details.** OAuth usage displays both five-hour and weekly remaining percentages with reset countdowns in `/api`, `/models`, and the input status line.
- **Recap model routing.** `/settings` → Helper models now also chooses whether background session recaps run on the LLM helper or on the current agent model.
- **API model catalog refresh.** `/api` and `/models` can discover models from all configured providers concurrently with a 5-second discovery deadline per provider, then add only new entries or replace existing catalogs with per-provider results.
- **Persistent `/goal` with automatic evaluator review.** Set an acceptance goal and an evaluator model; the focusable goal row stays below activity rows while ordinary turns run, Enter opens evaluator actions and report history, final responses are reviewed read-only, findings continue the main agent automatically, background waiting defers review, and PASS clears the goal.
- **Required subagent roles with automatic model routing.** Every subagent task declares `scout`, `implementer`, or `verifier`: scouts and implementers default to the helper route, verifiers default to the active main model, and explicit task models, preset models, and `main`/`helper` route overrides take precedence with fallback to main when no helper is set.
- **Role-specific subagent tool access.** Scouts and verifiers receive read-only tools plus `shell` with memory limited to list and read actions, while implementers receive all tools except `poll`, `plan`, nested `subagent`, `skill`, and `memory`; the policy is enforced in both schemas and native execution, and failed dependencies produce skipped results without starting new model sessions.
- **Live model catalog in the `subagents` skill.** Loading the skill appends the current complete catalog of enabled providers with their configured model IDs and display names, so delegation selects a valid model without guessing.

### Changed

- **Tool packages were reorganized.** Execution, validation, cancellation, background work, result caching, and registry code live under `tools/runtime`; file tools live under `tools/files`; web tools live under `tools/web`; task-local path resolution is centralized in `workspace.py`.
- **Tool schemas are stricter and self-contained.** Schemas reject unexpected fields, encode action-specific requirements and bounds, supply optional defaults before handlers run, and retain non-strict handling only where genuinely free-form data is required.
- **`plan` is a regular stateful tool.** Plan operations now pass through shared schema validation, hooks, execution logging, and tool-result delivery before updating the live checklist and `.plan.md`; at least three steps are required for new plans.
- **`patch_file` applies independent patches sequentially.** Successful matches are written even when another patch in the same call fails, and the result identifies failed indices, nearby matches, per-patch hunks, and accurate line statistics.
- **DOCX operations use a compact native interface.** The `docx` tool now centers on `create`, `edit`, `inspect`, and topic-based `help`, uses current block IDs for surgical edits, supports rich runs inside table cells, and validates note references and semantic block input more strictly.
- **PPTX creation, editing, parsing, and rendering were consolidated under the packaged `pptx_engine`.** Operation schemas now validate required slide, element, image, table, crop, opacity, movement, and size fields before execution.
- **Background execution has run-scoped delivery.** Shell jobs use bounded head/tail output buffers, chunked binary reads, throttled UI invalidation, cancellable live rows and overlays, and a shared wake-up channel for shell and subagent results; oversized completion notices remain expandable through the receiving run’s result cache.
- **Subagent orchestration and display were strengthened.** DAG phases use dedicated scheduler models, progress updates refresh once per second, each task exposes live token usage and cancellation, independently attached subagents name their model and split cache, input, and output counts in the same `c ↑ ↓` form as the input status line, completed results reach the main agent reliably, and subagent usage contributes to session and status totals.
- **The subagent system was simplified.** The duplicate sync entry point, orchestrator facade, legacy progress log, `items`/`stages` pipeline templates, progress-only reply heuristic, and per-task `mode` are gone: delegation is `prompt` or `phases[]` with optional presets from `/agents`. Subagents share one streamed model-call path with a single silent retry, tiered context/wall-clock budgets (500k tokens and one hour for a single subagent, 1M tokens and two hours for phased runs, no iteration cap), run-dir-scoped progress and scratchpad paths, and a minimal system prompt (project `AGENTS.md` plus preset, without skills catalog, MCP listing, or memory). The bundled presets are now `research`, `implement`, and `audit`.
- **Queued input preserves message boundaries.** Messages submitted during a turn run sequentially as separate turns, appear as up to three graduated cards, and can be recalled one at a time into a reversible draft stack rather than being merged into one request.
- **`Ctrl+X` cancels live work.** It stops the focused background or subagent row, the job shown in an overlay, or all cancellable rows when none is focused, and interrupted work is recorded visibly.
- **Session replay is more complete.** Resumed sessions print their full visible history, while `Ctrl+O` reconstructs the current session in compact or expanded form and is disabled during unsafe reasoning-stream redraws.
- **External-change tracking no longer scans the entire project.** Only files successfully used by the agent are monitored for later external modification, and agent-authored writes are excluded from the notice.
- **Streaming tool presentation is quieter and clearer.** Partial native calls show a single compact preview, `read` and `grep` stay hidden while their arguments stream, file paths are shortened inside the workspace, create and patch content wraps without clipping, and patch previews include nearby unchanged lines.
- **The input and status areas were refined.** Clipboard insertion preserves word boundaries and avoids duplicate spaces, model switches refresh immediately, terminal titles track sessions correctly, background commands show a clock marker, and system-prompt and subagent tokens are included in the relevant usage displays.
- **Provider retries now cover all API failures consistently.** Stream idle timeouts, provider-requested delays, incomplete responses, partial-output recovery, terminal-event validation, and malformed native calls share one retry path across providers.
- **Prompt-cache configuration and accounting were normalized.** `prompt_cache` is boolean, defaults on only for native Anthropic, tools are passed directly without bound-provider wrappers, and cache creation and cache reads are billed with separate factors in sessions and statistics.
- **History compression uses a detailed engineering handoff prompt.** Compression output may use up to 16,384 tokens, preserves decisions and verification state, and automatic round summaries are applied only when their source history is still current.
- **Session persistence and statistics share one accounting pipeline.** Provider usage takes precedence over estimates, cache costs and compressed history are handled consistently, subagent totals persist with the session, old summaries are recalculated with current prices, and timestamps use local time instead of a fixed timezone.
- **Long-term memory selection is relevance-based.** Project and global entries are bounded and selected against the current request; the single enabled-state setting controls both prompt injection and tool availability, while automatic model cleanup remains disabled.
- **Skills no longer gate tools.** Loading a skill supplies instructions only; built-ins cannot be edited or deleted, user skills retain full management, and obsolete active-window and registry compatibility state was removed.
- **Configuration, hooks, prompts, commands, agents, logging, sessions, insights, PPTX, and Telegram were split into focused modules.** Shared mutable state, compatibility facades, local duplicates, and stale exports were removed where no current caller remained.
- **Logs separate concise operational records from full payload diagnostics.** Loguru is used throughout, request/turn/subagent/tool context is propagated consistently, and verbose tool data is retained without overwhelming normal logs.
- **Documentation is now English-first.** `README.md`, `DOCS.md`, and the changelog are in English, while the Russian README moved to `README.ru.md`; package data and runtime dependencies were updated for wheel installations.
- **Providers now come in two API families.** `/api` and Telegram ask for OpenAI-compatible or Anthropic explicitly at creation, and the family can be switched afterwards (keys, models, and prices are kept; the base URL is confirmed against the new family). Stored `(type, api_format, base_url)` triples are normalized on load, legacy aliases keep working, and on a `type`/`api_format` conflict the format wins with a warning. ChatGPT OAuth stays a separate connect flow.
- **Model routers support two execution strategies.** Sequential mode falls back in route order and can enforce an optional response timer; simultaneous mode starts every route in parallel, keeps the first response, and cancels the remaining requests.
- **Swarm mode is cost-aware.** The orchestrator uses the smallest sufficient pipeline (`Implement` → `Verify` for known surfaces, one `Scout` → `Implement` → `Verify` when investigation is needed), forbids redundant role coverage and repeated reconnaissance, accepts an evidence-backed verifier PASS without re-review, and routes `LOCAL` failures to cheap targeted fixes and `DESIGN` failures to main-model implementation followed by a fresh verifier.
- **Large pastes stay compact.** Pasted blocks above 5,000 characters keep their full text in the history file but use a compact hashed marker when recalled with Up, shown through history autocomplete, or loaded after restart; legacy oversized entries load compactly as well.
- **Input rendering is cached.** Word-wrap measurements are memoized per text and width, and tool schemas are deep-copied from the cache so callers cannot mutate shared snapshots.
- **Anthropic system handling.** The system prompt is prepended to the first user message instead of being sent as a separate top-level field.

### Fixed

- Fixed `memory list` and `memory delete` reading a nonexistent attribute, and prevented disabled memory from leaking into prompts or tools.
- Fixed omitted optional tool arguments reaching handlers as missing keys, numeric coercion accepting invalid values, duplicate tool registration, and several action-specific schema errors.
- Fixed ChatGPT OAuth native-tool schema failures, continuation pairing, subagent streaming, and five-hour usage reporting.
- Fixed stalled or duplicated shell output, oversized background results, stuck completion rows, missing wake-ups from subagents, and repeated or missing background notifications.
- Fixed background results automatically restarting the agent after the user interrupted it; completed work now remains pending and is attached to the next user message.
- Fixed subagents publishing their internal background tool results to the main agent, missing completion notifications, zero-width panels, incorrect start-mode labels, and unreliable cancellation.
- Fixed provider reconnect behavior so exhausted retries preserve the longest partial response and report the actual terminal error instead of discarding streamed work.
- Fixed `Ctrl+O` replay state, duplicate historical background messages, queue editing, pasted-text spacing, terminal-title refresh, and several menu redraw and focus issues.
- Fixed `/git` failures around commit viewing, selected paths, diff context, pagination, and returning from commit or stash operations.
- Fixed DOCX output-path handling, table-cell rich content, note references, table-of-contents field updates, and multiple generation and inspection edge cases.
- Fixed `web_search` and `web_fetch` retries and result formatting, and corrected `read` and `web_search` compact rendering after the UI API changes.
- Fixed cost and token undercounting across cached input, cache creation, compression, restored sessions, system prompts, and subagent work.
- Fixed command scheduling so immediate menus open during an active turn without corrupting scrollback, while state-changing commands remain serialized.
- Fixed API and command menu edge cases, active-model switching during a round, exact native tool-call pairing when restoring sessions, and compression token persistence.
- Fixed the interactive import chain on Windows, local virtual-environment propagation to shell processes, localized time display, and configuration defaults that previously produced invalid runtime states.
- Fixed environment proxies breaking API calls: API traffic now uses only the explicitly configured proxy (`/proxy` or per-key) and ignores `ALL_PROXY`/`HTTP(S)_PROXY`, while a bare `socks://` scheme is normalized to `socks5h://` with an actionable error for anything else.
- Fixed router loading crashing on non-list `routes`, provider cache keys failing on non-string values, empty model names leaking into the model list, MCP tool names with empty server or tool parts, and LSP diagnostics re-open swallowing errors behind a broad catch.
- Fixed usage accounting when only a total token count is reported, plus several `agent` test-suite failures around event signatures, depot paths, and headless handling.

### Removed

- Removed the fenced text tool-call protocol, `/tool_format`, its parser and repair stack, and all runtime switching between fenced and native execution.
- Removed the model-facing `diagnostic` tool and combined LSP diagnostics; `lsp_references` remains the read-only LSP tool, while standalone repository diagnostics are available under `scripts/`.
- Removed the legacy `.data/skills/default` copy, the skills registry and tool-gating contract, obsolete workflow modules, and unused compatibility facades and exports.
- Removed broad workspace snapshots, redundant reasoning translations, duplicate Telegram presenter messages, and other dead state identified during the architecture and UI audits.
- Removed the native Gemini transport (`google_provider.py`): Gemini is served through the official OpenAI-compatible endpoint, legacy `type: google` definitions migrate to it automatically, and the shared HTTP client builder in `BaseProvider` is now the single place for timeout, limits, and proxy settings.

## [1.1.0] — 2026-08-22

This release improves model and interface settings, streaming and background-task resilience, and the accuracy of context and cost accounting.

### Added

- **Role and memory management in `/settings`.** The custom role prompt can be viewed, edited through `$EDITOR`, enabled, and disabled; long-term memory now has a toggle and controls for project and global entries.
- **Expanded interface configuration.** The menu now includes patch-diff mode and detailed editing of `ui.json` values; patch rendering gained explicit hunks, separators, and a compact streaming preview.
- **Configurable stream idle timeout.** The maximum wait for the next chunk can be set in model parameters from 1 to 3,600 seconds.
- **Experimental WebSocket support for ChatGPT OAuth.** The persistent connection is enabled explicitly through `extra.websocket: true`, preserves the Responses chain, and safely falls back to SSE before response output begins.

### Changed

- **The default context window is 1M tokens, controlled by one constant.** Models without an explicit `context_window`, routers, and unknown models use `models.DEFAULT_CONTEXT_LIMIT`; old implicit 128K values migrate without changing explicitly configured limits.
- **Streaming and retries are more resilient.** All providers validate terminal events, incomplete responses resume without losing already displayed text, malformed native tool calls are not executed, and retry delays have a safe minimum.
- **Background commands process large output in chunks.** Output is limited with a head/tail buffer, UI updates are throttled, terminal stdin is not inherited, and completion no longer creates an automatic resume loop.
- **Images are sent to the primary model first.** The image helper is used only as a fallback when the gateway rejects or fails to pass the attachment.
- **Token and cost accounting now includes prompt caching.** Cached input is displayed separately, billed with the provider’s coefficient, and correctly persisted in sessions and statistics; compression uses the shared streaming transport.
- **Shell commands use the project’s local virtual environment.** When `.venv` or `venv` exists, child processes receive the corresponding `VIRTUAL_ENV` and `PATH`.
- System prompts and the visual presentation of thoughts, statuses, history, and tools were updated; the frontend-design skill was shortened and refreshed, and the separate web skill was removed.

### Fixed

- Fixed streaming and background-command hangs, an empty user message after a background slash command, and incorrect notifications while waiting.
- Fixed HTTP 400 errors in ChatGPT OAuth continuations, reuse of partially consumed WebSockets, and recovery from temporary provider errors.
- Fixed token undercounting after waiting for background work, cached-input estimation, and mismatched 128K/200K fallback context limits.
- Protected unreadable configs and pinned sessions from being overwritten; strengthened lazy-import boundaries, process termination, logging, and notification escaping.

## [1.0.1] — 2026-08-17

A minor release after `v1.0.0`, focused on ChatGPT sign-in, headless reporting, planning, and interface resilience.

### Added

- **ChatGPT OAuth sign-in.** Added browser authentication with PKCE, automatic token refresh, separate secure storage, and subscription status display.
- **Expanded headless reporting.** `run --full-json` outputs a complete turn report with model responses and tool calls, while regular mode prints a final summary to stderr.
- **Live execution plan.** The `/plan` command and dynamic panel show the current and next steps, mark completion automatically, and persist the session plan.
- **More informative interface.** Added desktop notifications for long turns, a running-tool indicator, a background-task waiting state, and settings controlling block display detail.

### Changed

- **Subagent orchestration.** Delegation prompts were synchronized around a single `tasks[]`/`phases[]` call; wall-clock and context limits were added, and task display and termination were improved.
- **Streaming and output.** Adjacent `read`/`grep` operations are grouped into a compact block, tokens are shown in a consistent `↑input ↓output` order, and replay and history preserve output structure more accurately.
- **Settings and commands.** Improved `/api` navigation, tool display settings, the retry indicator, plan handling, and input history behavior.
- **Memory and prompts.** Automatic fact extraction was disabled; fenced/native-mode rules and tools were synchronized.

### Fixed

- Fixed resource leaks, result handling, and thought display.
- Eliminated interface hangs caused by project statistics in large working directories.
- Fixed repeated or empty `patch_file` operations, timestamps disappearing after `Ctrl+O`, numbered lists, and several `/models` issues after deleting the active provider.
- Fixed Windows `fchmod` portability issues, ChatGPT OAuth latency, and outdated tests.

## [1.0.0] — 2026-08-14

The first stable release. Version 1.0 brings together a major development cycle covering the agent, terminal interface, documents, providers, and reliability into a complete product ready for everyday use.

### Highlights

- **Native DOCX support.** The agent can create and carefully edit documents, preserve structure and formatting, and add equations, charts, footnotes, sources, headers and footers, watermarks, and other Word elements.
- **Native PPTX support.** Added presentation creation and editing, slide and object operations, content inspection, and local preview rendering for result verification.
- **Model routers.** Multiple models from different providers can be arranged into an ordered fallback chain: when one route is unavailable, the application automatically continues through the next.
- **Dedicated helper models.** The `/helpers` command independently selects models for history compression, session summaries, memory, analytics, and image processing without changing the primary working model.
- **Complete application packaging.** The project gained package configuration, a dependency lockfile, and the `necli` console command, making CLI and headless modes equally predictable in development and automation.

### Added

- **Image understanding through the selected image model:** user images and images found by tools receive detailed descriptions that are stored with the session and remain available after restoration.
- **The `/tools` command** provides a unified overview of available agent capabilities.
- **Expanded hooks:** request-submission and agent-stop events can validate input, account for the selected model, and resume unfinished work when needed.
- **Session notes** preserve important current-task context between rounds and after resuming a conversation.
- **New built-in skills and agent roles** for documents, presentations, research, web tasks, testing, review, security, and coordination.
- **Improved long-term memory:** a unified entry-management tool, clearer viewing, automatic duplicate cleanup, and careful handling of priority context.
- **Expanded `/insights` analytics:** communication-history reports are more complete, better presented, and respect the selected interface language.

### Changed

- **The agent loop and streaming were substantially reworked:** responses, reasoning, and tool calls are displayed more smoothly and quickly without duplicate execution; the agent can properly continue after unexpectedly interrupted reasoning.
- **The terminal interface now has a consistent style:** menus, hints, headings, settings screens, and onboarding were updated. Card search now understands multiple words and partial matches.
- **The working line is more informative:** it shows time, tokens, cost, context size including the system prompt, and current activity more accurately, while long reasoning takes less space.
- **Providers and models are more flexible:** model discovery, API-key rotation and display, proxy settings, retries, and compatibility with OpenAI-, Anthropic-, and Google-compatible APIs were improved.
- **Subagents are more resilient and understandable:** phase orchestration, short task labels, current-action display, context limits, worktree isolation, and parallel-process termination were improved.
- **Commands and settings are synchronized:** help, completion, execution ordering, and command availability now come from a shared registry; entered command history is retained for one week.
- **Logs are more useful for diagnostics:** connected round and request context was added, and file locations, rotation, and error messages were improved.
- **README and DOCS were fully updated** for the stable architecture, current commands, installation, interface, tools, and project structure; the main README is available in Russian and English.

### Fixed

- Eliminated delays that noticeably slowed streaming and preparation of the next request for long responses and large histories.
- Fixed races while saving settings, sessions, and memory, as well as termination of background commands and parallel tasks during cancellation or exit.
- Stabilized interruption through `Ctrl+C`: the active tool is canceled without breaking the interface, leaving stuck processes, or incorrectly continuing the round.
- Fixed accounting for the last token, cached tokens, context utilization, and statistics after session compression or restoration.
- Removed duplicate responses, errors, reasoning blocks, and native tool calls; history and `Ctrl+O` replay now reconstruct the original conversation more accurately.
- Improved DOCX/PPTX preservation during complex editing by fixing equations, charts, object relationships, grouping, geometry, rendering, and result validation.
- Fixed dozens of smaller issues across menus, the Telegram bridge, MCP/LSP, web/image tools, memory, background commands, and headless JSON output.

---

## [0.19.0] — 2026-08-05

### Added

- **Live `Working` block:** shows agent progress, context and token consumption, active tool calls, background tasks, and subagent progress; completed tasks are highlighted in green, and `Ctrl+C` correctly cancels the running tool.
- **Token balance accounting:** separate input/output and cache read/write metrics, plus total cost, are displayed in the interface and available to the agent.
- **Reworked `/help`:** content is split into compact modules with updated descriptions of current tools, commands, and keyboard shortcuts.

### Changed

- **Background execution** streams tool output and reliably terminates child processes together with their process group when canceled.
- **The subagent panel** correctly expands each item and shows the current action instead of stale streamed text.
- Removed the SSH command and modules, as well as obsolete model definitions; documentation and screenshots were updated for the current interface.

### Fixed

- Normalized word wrapping in the input field and the `Ctrl+Alt`, `Alt+Delete`, and `Ctrl+C` shortcuts while tools are running.
- Fixed web-tool display, an extra blank line, streaming context-pruner behavior, and persistence and display of agent thoughts.

---

## [0.18.0] — 2026-08-02

### Added

- **`ui/shell.py`** — a single persistent `prompt_toolkit.Application` for the entire session. The screen is divided into a static scrollback area and a dynamic zone inside the application; the Rich → prompt_toolkit bridge preserves the previous appearance without competing `rich.live.Live` instances.
- **`ui/overlays.py`** — interactive bottom-zone widgets (`select_menu`, `panel_menu`, `ask_text`, `confirm`) with the previous return protocol. All interactive commands and free-form menu input now use overlays.
- **`commands/agent_queue.py`** — a strictly sequential queue of agent turns that collects and combines messages entered during a response.
- **The subagent panel is now interactive:** an indicator row under the input field, `↑↓` navigation through agents and `←→` through phases, pagination, and Enter for details. Tasks waiting for a semaphore slot have a separate `queued` status.
- **Slash-command and `@file` completion:** suggestions appear below the input field while typing, are selected with arrow keys, and accepted with Enter; the panel height never exceeds half the terminal, and file search does not recurse through directories.
- **Interactive `/stats`:** five tabs (session, turns, models, tools, history), navigation, periods, sparklines, context and cost bars, and localized metrics, labels, time units, and plural forms.
- **`/autoprune`** — settings for read deduplication, collapsing tool output, round compression, safe compression, and context thresholds for providers without prompt caching.
- **An API-key input field in `/api`** and an Enter-to-submit hint.

### Changed

- **The UI was completely redesigned:** all menus now use cards and flat lists with a shared palette, columns, scrolling, and contextual hints. Autonomous orchestration mode was renamed to `swarm`.
- **The input field is always available**, including while the agent is responding: turns run as background tasks rather than a blocking `await` in the main loop. Queued messages appear as `  ❯ …` rows above the field; `↑` removes the entire queued batch and returns its messages to the buffer for editing.
- **The input row** is `❯ ` between two horizontal lines with an empty line below the border; the mode indicator and working directory are shown in the status row. Spacing between the echoed question, thinking, response, and input field was normalized; the model and an unnecessary service label were removed from thinking.
- **Slash commands that leave no output run in parallel** with the active agent; `Tab` switches between agent/planning/swarm even when the field is not empty, and changing providers does not alter typed text.
- **Permissions and `poll`:** a compact prompt displays `icon Tool (target)`, four allow levels, and one one-time deny option; session and permanent deny remain in `/permissions`.
- **The `read_file` tool was renamed to `read`.** File and directory reading is more compact and supports extensionless files; rendering of `read`, `grep`, and `image_search` results was improved.
- **Context autoprune** for providers without caching removes stale and duplicate reads, collapses old tool results, and safely compresses history; empty sessions are deleted by `.data/` automatic cleanup.
- **System prompts and tool schemas were reworked:** native and fenced formats have separate instructions; planning, result validation, batching, and subagent rules were clarified; schemas now use a consistent English format.
- **Session recaps** are generated in the background without blocking input and cover the last ten messages.
- **`Ctrl+O`** persists and redraws native `reasoning_content` blocks, including `thoughts (raw)`, in full replay; the model was removed from the thinking row.
- Automatic Python-change checks through Ruff/Pyright and file undo/redo were removed; `/decompress` and its related dead code were also removed.
- The project test suite was removed; README and technical documentation were aligned with current commands, tools, and interface behavior.

### Fixed

- **API keys are no longer printed in plain text** during entry; the field is masked.
- Removed every `rich.live.Live` instance from the rendering path so they no longer compete with prompt_toolkit for cursor control.
- Tool labels are printed once and remain static; the live zone keeps a stable indicator without changing names and arguments.
- Exactly one empty row is maintained between the static and live zones; duplicate blank lines, extra spacing, and redraw artifacts were removed.
- Large overlays are cached by state version; `/models` no longer rebuilds hundreds of rows on every stream frame.
- Fixed escape sequences being printed literally and the delay when closing menus with `Esc` by reducing the `Esc` / `Esc+Enter` timeout to 120 ms.
- Open interactive commands freeze their frame: SSE deltas, the ticker, status, and deferred agent output no longer redraw the menu.
- Both input-field lines are hidden in overlays; the bottom zone for regular input, overlays, and completion never rises above the middle of the terminal.
- The permission panel is separated from static output by exactly one blank line; service results from slash commands appear in the status row and do not clutter scrollback.
- Fixed model synchronization in `/api`, unreachable `xhigh`, returning through `← Back` from `/params`, session and subagent display, `Ctrl+C` during a tool call, and clearing stale undo state when starting a new session.
- Native `reasoning_content` and attached images are correctly persisted in history; multiple images no longer overwrite one another.
- Stabilized the deferred-message queue and early exits from the subagent orchestrator; misleading `0.0s` timing is hidden for `read` and `list` operations.
- `shell` blocks `sudo`.

---

## [0.17.0] — 2026-07-24

### Added

- **`grep`** — searches file and directory contents while ignoring dependencies, caches, and build artifacts; it also accepts a path to a single file.
- **`web_fetch`** — fetches URL content independently of web search.
- **New built-in skills and subagent presets:** deep-research, docx-mastery, fronted-design, and roles for auditing, testing, security, and research.
- **`/help`** — grouped help generated from a shared command registry.

### Changed

- **Agent prompts were reworked and split by call format:** native function calling and fenced calls have separate instructions; minimal-change, result-verification, and independent-call batching rules were strengthened.
- **File tools were simplified:** obsolete file-management and git-patch operations were removed; `patch_file` supports an empty replacement.
- **SSH integration and the `/ssh` command were removed.**

### Fixed

- Native tool calls: progress display, malformed or empty argument handling, correct `Ctrl+C` interruption, and elimination of duplicate calls.
- Sessions, model menus, completion, Telegram menus, and display of subagents, plans, and tool results.

---

## [0.16.0] — 2026-07-19

### Added

- **Tool argument validation** (`tools/arg_validation.py`). Tool-call arguments are checked against the schema before invoking a handler: parameter-name aliases (`source`→`path`, `cmd`→`command`, and others), type coercion (`"42"`→`42`, `"true"`→`True`), and precise diagnostics instead of unclear symptoms deep inside a handler.
- **API-key rotation.** Multiple keys can be assigned to one provider; after a rate limit, the request is automatically retried with the next key. Keys can be named, and `/api` shows a list with masked values.
- **Text search in `/models`**, the full provider model list, and closing the menu with `Esc`.
- **`extra.use_bearer_auth`** for Anthropic providers, allowing Bearer authentication through the provider JSON config.

### Changed

- **The toolset was reduced to 22 tools.** Removed `apply_diff` (git patch), `find_files`, `grep_files`, `ls`, `mkdir`, `copy_file`, `delete_file`, and the old `write`; file operations were consolidated into `read_files` / `patch_file` / `create_file`. The project tree was removed from the prompt. Tool signatures were cleaned up, along with dead code and outdated tests.
- **Provider prompt caching.** A stable `session_id` is kept per instance, including calls with kwargs, which previously created new sessions and disrupted caching; cache prefixes are persisted between requests, and `anthropic_provider` was reworked.
- **Anthropic gateway settings were moved into configuration.** Headers, session ID, billing header, aiohttp, and delivery of the system prompt as the first message are now configured through `default_headers`/`extra` in provider JSON definitions, including custom providers, rather than hardcoded in the source.
- **The `aerolink` provider was removed** from the built-in catalog.
- **Prompt:** stronger emphasis on batching independent tool calls.

### Fixed

- **Pasting an image from the clipboard** (`Ctrl+P`).
- **Request interruption** across providers.
- **Native mode:** skill-gated tools become available immediately after loading the skill rather than on the next round.
- **Duplicate requests** caused by malformed model `tool_calls`.

---

## [0.15.0] — 2026-06-23

### Added

- **Autonomous orchestration mode (`master`).** The main agent can carry a task through to completion by splitting it into subagent phases without user involvement. The bug-hunting protocol was strengthened, `shell` was allowed in autonomous mode, and hallucination safeguards prevent the agent from reporting actions it did not perform.
- **Automatic checks for Python changes.** Every edited or created `.py` file is queued in the background for `lsp_diagnostics` + `ruff` (`tools/auto_checks.py`); the result arrives as a notification, so duplicate checks are unnecessary.
- **The `/proxy` command** (`commands/menus/proxy.py`) configures a proxy directly from the menu.
- **Delivering the system prompt as the first message** for proxies that override the system role: the system prompt is sent as the first user message because the provider would otherwise ignore it.
- **`ruff` configuration** in `pyproject.toml`: a pragmatic rule set (E/W/F/I/N/UP/B/C4/SIM/RUF/PIE/PERF/ASYNC/LOG/TID), per-file ignores for `tests/`/`scripts/`, and a `format` section.
- **`git_stats.py`** — repository statistics for the status row and project.

### Changed

- **The provider catalog was reduced to eight key providers** and pricing/models were updated for June 2026: `aerolink` was added; `cerebras`, `cohere`, `deepseek`, `fireworks`, `hyperbolic`, `llamacpp`, `mistral`, `perplexity`, `sambanova`, `together`, and `vllm` were removed.
- **The system prompt was split into modules** (`prompts/_core`, `_interaction`, `_tooling`, `_quality`, `_modalities`, `_subagents`, `_workflow`, `_autonomous`): sections were condensed, tool material was consolidated into section S5, and tool signatures are rendered from `TOOL_SCHEMAS`.
- **Tool output compression** truncates long results while allowing them to be expanded in full.
- **Skills were split** into default (tracked by git) and user (ignored by git); `bot-dev` became a user skill.
- **Memory:** timestamps were added to entries, and priority (pinned) facts are anchored in the prompt.
- **UI:** white selection highlighting in menus, theme previews in onboarding matching `/themes`, simplified token output in the status row, headings up to 200 characters, and a fixed session-menu width.
- **Recaps are shorter** at one or two sentences, and the planning-mode prompt was clarified.

### Fixed

- **Fenced-call parsing:** inline `:::call` markers, stricter stopping after a call, notification when looping on one tool, and resilience to garbage in result bodies.
- **`read_files`:** parsing line ranges separated by a colon.

---

## [0.14.0] — 2026-06-16

### Changed — Orchestration

- **The workflow subsystem was removed.** The `workflow` tool, `/workflows` command, Python orchestrator (`workflows/runner.py`), and related state artifacts were deleted. All orchestration is now performed through one `subagent` tool call, with phases, pipelines, and fan-out expressed directly in its arguments.
- **Subagents now support phase orchestration in one call.** `subagent` accepts `phases: [{name, tasks}, ...]`, where phases run sequentially and agents within a phase run in parallel, as well as `items + stages` for item pipelines. Specs are normalized in `tools/subagent_specs.py`. Every task must include `phase` for grouping and `label` for a short name in the live panel; without them, the panel displayed generic `Agents`/`Sub1` labels. One call runs the entire pipeline and marks each completed phase in green, so there is no need to invoke `subagent` once per phase and wait.
- **`isolate` defaults to `false`.** By default, subagents write directly to the shared working directory, so work must be divided into independent slices, with each subagent owning separate files. `isolate=true` gives each one a separate git worktree.

### Added

- **The `/insights` command** analyzes all saved sessions into a detailed HTML report in a usage-analytics style, covering at-a-glance information, work areas, achievements, friction, features to try, patterns, and suggested AGENTS.md additions in the interface language, while also extracting durable facts into long-term memory. Local metrics are computed locally, and the model (`api_insights`, clean context) returns structured JSON analysis. Reports are saved to `.data/insights/report-<ts>.html`.

### Other

- LSP: correctly closes the subprocess transport and joins the loop thread during shutdown.
- `read_files`: a colon separates line ranges (`lines="10:60"`).
- `/tool_format`: rebuilds API history when switching.
- Themes: previews in `/themes` and onboarding now use the current compact borderless format.

---

## [0.13.9] — 2026-06-12

A major reliability pass over orchestration (subagents and workflows), context handling, and agent behavior, found and fixed through live headless runs and code auditing.

### Fixed — Subagents and Context

- **Subagent context pruning.** The subagent sent raw `session.messages` to the model on every iteration and grew context linearly (54 tool calls ≈ 350k tokens). `_pruned_messages()` now cleans history before every call, as in the main loop.
- **The subagent system prompt was reduced by about 2.7k tokens per iteration.** Sections unavailable or unnecessary to subagents were removed: S8 WORKFLOWS, S9 SUBAGENTS, S7.3 ORCHESTRATION, and S2/S2.1 (responding to the user). The prompt shrank from 8.9k to 6.1k. In a real multi-file run, token use dropped from 137k to 88.6k (−35%).
- **A functional token-budget backstop.** The guard read `buffer.total_tokens`, but `buffer=None` on the primary tool path, so the limit never triggered. Tokens are now accumulated on the runner. The limit was raised from 350k to 1M.
- **Budget and iteration stops report an error.** Exhausting the budget or iterations returned `error=None`, causing workflows to treat unfinished work as complete success. It now returns an explicit error while preserving completed text.
- **Neighbor sleep-polling was removed.** A subagent slept while waiting for a file from another subagent that did not exist. Sleep-for-peer is forbidden; `wave_size` is passed so a lone worker knows it has no peers; `progress.md`/scratchpad are read once and never polled.
- **Model-call timeout.** A stalled provider stream no longer blocks a subagent forever (`asyncio.wait_for`, 240 seconds).

### Fixed — Workflows

- **Error status for failed agents.** With `fail_fast=False`, failed agents were silently recorded and the tool returned `exit_code=0`, so the main agent saw a successful result despite failure. It now returns an error and a list of failed agents.
- **State finalization on Ctrl-C or cancellation.** `run()` caught only `Exception`; `KeyboardInterrupt`/`CancelledError` left runs permanently marked `running`. `except BaseException` now finalizes every running phase and agent.

### Fixed — Tools and Output

- **Relative paths resolve from `--workdir`.** The working-directory ContextVar was not propagated into the `run_in_executor` thread, so paths resolved from the process cwd. The context is now copied with `copy_context().run`. This affected read/write/patch/shell.
- **Retry delay floor.** A proxy sent `Retry-After: 0`, causing eight immediate wasted retries followed by failure. The minimum delay is now 1.5 seconds.
- **`0.0s` is hidden for read/list.** Instant operations displayed a misleading `0.0s`; write/patch showed `0.0s` instead of streaming time.
- **Failed shell calls show the output tail**, containing the error text, rather than the beginning (`[stderr]` plus the start of the traceback).
- **LSP: precise reason for unavailability** plus a suggestion to use `grep_files` as a fallback.
- **Headless `--json`: errors are emitted as JSON to stdout** for CI and cron rather than plain text to stderr.

### Changed — Agent Prompt

- A “solo or orchestration” decision in S7.3 before substantial work; an explicit user request for a workflow overrides the heuristic.
- “Locate then narrow” reading (grep/LSP followed by a small range) instead of reading entire files.
- A workflow-pattern library with pipeline as the default, barrier as an exception, fan-out followed by verification, adversarial verification, and loop-until-dry.
- Duplicate behavioral sections were removed by merging S3.5 into S3/S7.1.
- Clear guidance that `isolate` prevents overwriting but same-region merges can still conflict, so distinct files are preferred.
- All skills are visible in the catalog after removing `disable-model-invocation`, with descriptions rather than names alone.
