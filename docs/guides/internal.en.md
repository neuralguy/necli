# architecture | Architecture

One executable offers four interfaces. They differ in input, approvals and delivery, not in who executes the task. Follow a request such as “Find the entry points and run a test” through the layers.

## entry | From process to task

1. `crates/necli/src/main.rs` passes `NativeComposition` to `runtime::main`. On return it cleans up unpacked resources and exits with the returned status.
2. The CLI parses a command. `cli` opens a conversation, `tg` accepts bot messages, `run` handles one task, and `serve` listens for HTTP requests.
3. The CLI connects `terminal_root`, `telegram_root` or `headless_root` in `necli/src/bootstrap/` to `necli-runtime`. The IDE has its own entry point in `necli-ide/src/desktop.rs` and uses the same runtime.
4. The engine receives an `AgentRunRequest`. The first model response might request a search, the next a read, and a third a test. Interfaces consume events as these operations happen instead of reconstructing them from the final text.

## layers | Ownership by package

| Package | Owns | Example change |
| --- | --- | --- |
| `necli` | Composition, CLI, HTTP | Launch option |
| `necli-core` | Models and port contracts | Shared event field |
| `necli-application` | Engine, plans, decisions, sessions | Loop continuation policy |
| `necli-infra` | SQLite, files, processes, settings | Journal write |
| `necli-providers` | Model protocols and routing | Stream conversion |
| `necli-tools` | Registry, handlers, MCP, LSP, SDK | Read a new input format |
| `necli-documents` | DOCX, PPTX, PDF | Preserve a table’s structure during editing |
| `necli-resources` | Bundled locales, themes and skills | A hint or theme setting |
| `necli-runtime` | Engine composition and lifecycle | Built-in tool registration |
| `necli-presentation` | Command workflows, menu data and queues | Markdown conversation export |
| `necli-terminal` | Input, widgets and rendering | A key in the diff viewer |
| `necli-ide` | Desktop composition and web UI | A desktop command handler |
| `necli-telegram-bridge` | Bot transport, pool and menus | Attachment delivery to a topic |
| `necli-telegram` | Standalone Telegram client | Standalone session startup |

## ports | Why the engine does not depend on the terminal

`necli-application` depends on `necli-core`, not concrete adapters. `ModelGateway` opens a `ModelConversation`, `ToolCatalog` supplies descriptors, `ToolExecutor` runs calls, `PermissionPolicy` decides and `SessionRepository` handles persistence. Composition selects the implementation of each port.

The CLI and IDE are independent executables. Both share `necli-runtime`, `necli-presentation` and the embeddable `necli-telegram-bridge`. Inspect the desktop dependency graph with `cargo tree --locked -p necli-ide --edges normal,build`. The source map links packages to files and type declarations.

## boundaries | Where to fix a problem

If JSON and the terminal both show a wrong result, compare the event with the `ToolResult`. A defect before the event belongs to execution or an adapter. If only one client is affected, check its projection and presenter. Do not repair incorrect source data in formatting code.

# engine | Agent loop

A single user turn can involve multiple model requests. A turn, a model response and a tool invocation have different lifetimes and events.

## prepare | Preparation and cancellation

`AgentEngine::execute` uses direct services or invokes a factory for this request. Preparation can return `Preparation::Finished` immediately or a `PreparedAgentTurn` with an execution profile, catalog and budget.

A `CancelOnDrop` guard covers the loop and is disarmed when it returns. Cancellation goes to `services.cancel()`, successful outcomes to `services.finish()`, and other errors propagate. Do not reinterpret interruption as an empty successful answer.

## iteration | One iteration

1. `agent/loop_kernel.rs` checks `max_iterations` and calls `before_request`. Policy can stop the run before contacting a provider.
2. Each request gets the available schemas again. It can return `Assistant` or `Stop` with a reason. The assistant message is appended to the conversation.
3. Native calls become `ToolCall` values. `should_continue` can end the loop with reason `complete`.
4. When calls or previously produced results exist, the executor handles the batch. `append_tool_results` associates results with the original calls. `after_tools` can stop the loop.
5. The other path calls `append_assistant_only`. Reaching the iteration limit returns `budget`, not proof that the task was completed.

## states | Turn lifecycle

```text
Created → Preparing → RequestingModel → ProcessingResponse
                           ↑                 ↓
                           └── ExecutingTools
ProcessingResponse / ExecutingTools → WaitingBackground
WaitingBackground → RequestingModel / ProcessingResponse / Finalizing
Finalizing → Completed / Interrupted / Failed
```

These are typical paths, not the full state machine. A tool can also start directly from `RequestingModel`. See `allowed_transitions` in `agent/turn.rs`. The three terminal states have no outgoing transitions. Waiting for background work is not terminal.

## events | Events and checkpoints

`ModelResponseReceived` holds text, usage, calls and an incomplete flag. `ToolStarted` and `ToolFinished` distinguish dispatch from the outcome. A `ToolCheckpoint` may lack a result. After a crash, evidence that a command started is not proof of completion.

`PlanUpdated` carries the changed plan. `HistoryArchived` follows durable publication. `TurnCompleted` describes the whole turn. Check the call ID, checkpoints and actual files before retrying an operation with side effects.

# providers | Model request path

Catalog access, opening a conversation and receiving a response stream are distinct checks. If discovery works but a request stalls, investigate each stage separately.

## prompt | Assembling context

Application services assemble instructions and workspace context in `prompts/`. Put general preferences in `/prompts`, repository rules in `AGENTS.md` and task-specific inputs in the message or attachments. A useful rule is “Run only this package’s tests and include the command in your report.”

Use `/reflect` to turn a discovery into project guidance. Review the edit for local paths, credentials and one-off constraints. `/poke` asks a short side question without adding the exchange to the history.

## gateway | Selection and events

`ModelGateway::open` takes a model selection. Each conversation exposes capabilities, request context and a `ModelEvent` stream. For a composite model `try_capabilities` can require creating the first route before the main request.

`openai.rs`, `anthropic.rs` and `chatgpt/` handle different protocols. Discovery, tool schema conversion, SSE parsing and response assembly live in `necli-providers`. Check partial tool calls in the stream before changing a handler.

## routing | Routing and costs

Run the same short prompt against each candidate before combining them. Sequential selection starts from the last working route. Parallel requests can incur multiple charges. Automatic selection depends on task classification and the configured helper.

`/helpers` separates auxiliary tasks such as summarization and image description. `/params` includes a timeout between response chunks. It is not the overall `--timeout` of a `run` invocation or `serve` task.

## network | Network and authentication

`/proxy socks5://127.0.0.1:1080` sets a global proxy. `/proxy off` clears it. An account-specific ChatGPT proxy takes precedence for that account. The global proxy affects Telegram too. If only one account fails, inspect it and sign in again via `/api` instead of deleting the profile.

# execution | Tool execution

A descriptor shown to the model is not a grant of permission. Execution checks availability, arguments, filesystem boundaries and the applicable policy.

## catalog | Registration and dispatch

`necli-runtime/src/tool_registry.rs` creates built-in registrations. A `RegisteredTool` connects a descriptor, handler and permission assessment. `RegistryToolCatalog` projects available entries according to mode, disabled tools and restrictions. MCP discovery tracks pending and revealed entries.

`RegistryToolExecutor` distinguishes unknown tools, disabled tools, incompatible modes and unrestricted filesystem requirements. If a tool is absent, check catalog and mode first. If a call appears without a result, examine the executor and recorded events.

## arguments | Argument validation

`runtime/arg_validation.rs` uses JSON Schema. Optional nulls and stringified containers are handled according to the schema. File contents starting with `{` in a string field must not automatically become an object.

Shape validation is distinct from runtime conditions. A valid `find` and `replace` pair does not imply a unique match. Preparing the operation lets the interface present a snapshot and proposed changes before approval.

## policy | Permissions and hooks

In `ConfiguredPermissionPolicy`, `deny` rejects, `allow` accepts and other values delegate to confirmation. Denial returns a nonzero result. Set minimum permissions in advance for unattended runs.

Profile `hooks.json` supports `UserPromptSubmit`, `PreToolUse`, `PostToolUse` and `Stop`. An event can contain a flat list of handlers or groups with `matcher` and `hooks`. Handler types are `command` and `http`. The executor skips pre-tool and post-tool hooks under filesystem restrictions. A hook is not an access boundary.

## operations | Built-in tools

| Tool | Input and outcome | What to check |
| --- | --- | --- |
| `read` | Path, offset and limit for files or directories | Request a range for long files |
| `grep` | Regex and/or `include` glob | Directory traversal skips hidden paths and build output |
| `create_file` | Complete new or replacement contents | Check for accidental overwrites |
| `patch_file` | Ordered unique-context edits | One failed edit does not roll back others |
| `shell` | Command and background mode | Verify exit code and effects, not just launch |
| `web_search` | Queries for configured sources | Inspect the primary source |
| `web_fetch` | URL, extracted text or raw HTML | Verify address and response |
| `plan` | Create, update, add and remove steps | `/plan` changes visibility only |
| `poll` | Questions and choices | A skipped question is not consent |
| `skill` | Skill name | Confirm it is enabled in `/skills` |
| `subagent` | Role, task and criteria | Compare the report with the actual diff |
| `workflow` | Filename or stored ID | Review snapshot and phase outcomes |
| `tasks` | Job ID, inspection or cancellation | Wait for terminal status |
| `finish` | Final result or yield to background work | Check pending jobs |
| `compress_history` | Continuation context | Preserve goal, decisions, checks and next action |
| `search_sessions` | Text fragment and filters | Use `read` with the returned virtual path |
| `expand_tool_result` | Truncated result ID | Use only if a truncation marker was returned |
| `docx` | Document, blocks and edits | Refresh IDs after edits |
| `pptx` | Slides, operations and export | Preview and validate |
| `pdf` | Pages, forms, assembly and extraction | Check order and page count |

## background | Background execution

A long-running job returns an identifier, not the final result. Retain the ID and check status, output and exit code. Cancellation does not roll back written files. `/tasks` opens archived worker logs, not a list of arbitrary OS processes.

Recognized `shell` test results keep only counts and one line per failure. The original log is not cached for expansion and the model receives no exit code suffix. Other truncated results remain available through `expand_tool_result` using the marker ID or background output reference for the current run.

# storage | Profiles and storage

The workspace contains the project. The profile stores settings, access and history. Copying a project alone does not move its conversations.

## paths | Profile layout

| Path | Contents and management |
| --- | --- |
| `config.json` | Selection, generation, auxiliary settings and preferences |
| `apis.json`, `chatgpt_auth.json` | Providers and authentication via `/api` |
| `ui.toml`, `themes/` | Theme and display overrides |
| `prompts/`, `user_prompt.md` | User instructions |
| `skills/`, `agents/` | Skills and roles |
| `hooks.json` | Event handlers |
| `sessions/sessions.sqlite3` | History, journal, search and related records |
| `sessions/<id>/` | Session files, including attachments |
| `telegram/` | Integration state |

`SettingsAdapter` checks overrides first. An invocation can use a snapshot of selected settings rather than reading them again for each request. Examples include the selected model, helper configuration and generation limits. Start a fresh invocation when reproducing a configuration issue.

## db | Inside SQLite

`session_db.rs` defines the tables. `sessions` holds history, summary and revision. `events` is an ordered journal associated with session and position. `documents` stores records by session and kind, `pins` holds pinned IDs and `messages` includes text and its case-folded search representation.

`payloads` stores keyed data and `refs` connects it to owners. A trigger releases payloads after the last reference is removed. Packing uses Zstandard. Avoid manual edits: deleting one history row is not equivalent to deleting a session in the interface.

## history | Active context versus saved history

`/autoprune` controls read deduplication, tool output folding and older context compaction. `/compress` summarizes context for the model. Replay, statistics and branching retain full history. A `history.json` search result is a virtual path, not necessarily a physical file.

Pin important sessions. Startup cleanup retains pinned sessions and the 100 most recent, but can remove other sessions older than 14 days. `/stats` opens the session overview. Use **1–4** for overview, turns, models and history. **S** sorts turns. `/stats 7` uses rolling days. In history, **P** changes the period and **G** switches between cost, tokens and turns. In Telegram, choose **Statistics** under `/status`. `/insights` generates a local HTML report. Estimated costs do not replace the provider bill.

## recovery | Recovery and migration

1. Stop every client using this profile, including bots and servers. Copy the full directory with database, WAL and attachments together.
2. Set `NECLI_HOME` to the copy and `NECLI_LOG_DIR` to a separate directory. Do not mix old and new clients on the same data.
3. The first access imports legacy sessions and pins in a transaction. The original copies are not synchronized with the database.
4. Check an existing session, attachment, search, model and a new conversation. `/export` makes a text copy, not a profile backup.

# interfaces | Interfaces and protocols

Terminal, Telegram, batch and HTTP share services but deliver events and handle decisions differently.

## terminal | Terminal and themes

Shared commands and menu data live in `necli-presentation/src/commands`. Terminal widgets, input and bindings live in `necli-terminal/src/commands` and `ui`. Custom keys apply to the main prompt. Menus have their own rules. For example **Tab** changes mode at the prompt but expands an approval preview.

Use `/ui` to preview a theme. **Enter** applies it, **Esc** cancels. Local `ui.toml` overrides survive theme changes. Edit keys inside existing sections instead of adding duplicate sections.

[Example](../examples.md#theme)

`max_fps` accepts integers from 1 to 240. This is a redraw ceiling, not an input delay. Invalid settings keep the last working appearance or the bundled default at startup. Submit a message or command after correcting the file.

## bot | Telegram bridge

Each bot in the pool is owned by one running instance. Updates, callbacks, menu state and attachment delivery live in separate modules of `necli-telegram-bridge`. Text fragments from one sender in the same topic are joined 500 ms after the last fragment. Commands and buttons are handled separately.

Check bot ownership in `/tg`, then the authorized chat and topic. For a request sent from Telegram, look for pending approvals and polls in chat. Desktop access through `/control` requires a connected terminal.

## protocol | HTTP contract

`GET /health` runs before token verification and makes no model request. `POST /run` requires the exact Bearer value when configured. The JSON object is limited to 1,048,576 bytes. Send `Content-Length`. `Transfer-Encoding` is not supported.

| Status | Cause | Check |
| --- | --- | --- |
| 400 | Invalid input or configuration | `prompt`, `stream`, types and model selection |
| 401 | Invalid token | `Authorization` header |
| 404 / 501 | Unknown path or unsupported method | Exact path and method |
| 411 / 413 / 415 | Missing length, large body or wrong media type | Headers and JSON byte count |
| 500 | Execution or cleanup failure | `error` and logs |
| 503 / 504 | Shutdown or execution timeout | Process state and `--timeout` |

## sse | Streaming and completion

[Authenticated SSE request in Bash](../examples.md#stream)

Set the same `NECLI_SERVE_TOKEN` in the client shell as on the server. Blank lines separate events. `chunk` carries partial text, `response` a model response and `tool` a tool result. Do not append the final text to the already displayed chunks a second time.

Once streaming begins, HTTP 200 has already been sent. Wait for `result` or `error`. A connection closing without either leaves the outcome unconfirmed. A successful response includes `ok`, `text`, `model`, `workdir` and `stats`: duration, model and tool calls, input, cache-read and output tokens.

# development | Development and extensions

Identify the owner of the behavior, input contract, observable outcome and failure case. Here are starting points for common changes.

## tool | Adding a tool

1. Define inputs in the `ToolDescriptor` schema. Choose category, policy, modes, roles and effect. Define what the user will see for approval.
2. Implement the handler in `necli-tools`. Leave structural checks to `arg_validation`. Check runtime conditions in the handler. Respect workspace and sandbox for paths.
3. Register `RegisteredTool` in `necli-runtime/src/tool_registry.rs` and connect runtime dependencies. Check visibility in Agent and Planning.
4. Exercise success, invalid input, denial, paths outside allowed roots, cancellation and result presentation. A nonzero tool result and an infrastructure failure are different outcomes.

## frontend | Adding a command or frontend

For terminal commands, inspect `commands/definitions/catalog.rs`: name, category, hint, handler and flags. Composition connects the actual action. Update both locales and interactive help. Check input, cancellation, return to menu and errors without losing selection.

For a separate frontend convert input into application requests and consume events. Put shared output in `necli-presentation` and transport in the adapter. Connect it to `necli-runtime` in its own executable. Do not branch on frontend names in the agent loop.

## integrations | MCP, LSP and skills

MCP exposes external tools over local stdio or HTTP. On HTTP 404 with an existing session ID the client can start a new session and retry once. Check server, address and availability in the selected mode.

LSP supplies code diagnostics. Install the relevant language server separately and check its command from the project before configuring `/lsp`. A skill is an instruction package, not a server. Rebuild and start a fresh executable after editing embedded resources.

## office | Document processing

`necli-tools/src/tools/files` handles tool parameters and delegates to `necli-documents`. DOCX separates parsing, text edits, tables, charts and serialization. Refresh block IDs after structural changes. PPTX operations and rendering are separate from PDF export. PDF extraction, rendering and editing share visible page geometry. Manual and flow layout use the same font shaping and measurements. Page assembly remaps navigation. Redaction builds a separate document from raster pixels

For a regression, make a minimal document, apply one edit, reopen the result and compare the affected object. Also check a neighboring unchanged object and preview the page. A valid package does not guarantee text fits on a slide.

## checks | Checking a change

Run applicable checks from the workspace root with a current Rust toolchain:

[Cargo commands](../examples.md#checks)

Use `cargo run --locked --bin necli -- cli` with isolated `NECLI_HOME` and `NECLI_LOG_DIR`. The development branch includes the `ported` integration tests. They may be absent from a release checkout. Exercise the real interface: a failing request, persistence after restart, HTTP response or return from a menu.

# sdk | Rust workflows

A Swarm workflow describes work and verification order. The host manages worker execution and publication. The workflow itself is native code running with your OS permissions.

## first | A minimal read-only task

Save this as `.necli/workflow/review.rs`. It starts one scout and returns a report without selecting any changes for publication.

[Source](../examples.md#workflow)

Select Swarm and ask to run `review.rs`. Review the snapshot before approving it. If the compiler cannot be found, set `NECLI_RUSTC` to an absolute path. For a compile failure inspect `stderr.log`. For task failure inspect the worker report.

## phases | Phases and dependencies

`Workflow::in_phase` enters a phase and closes it after the callback returns. `Phase::run` starts one task, `parallel` takes a batch. `Task` uses `acceptance` for measurable criteria, `depends_on` for previous results, `workspace_from` for starting workspaces and `schema` for structured output.

The scheduler forms waves of ready tasks. Only tasks in the current phase whose dependencies are satisfied can run. If tasks remain but none are ready, check for cycles. Do not assign the same files to simultaneous writers.

## verdict | Verification and publication

`TaskStatus::Ok` describes execution, `Verdict::Pass` describes the review. A verifier can run successfully and reject a change. Compare `criterion_results`, `files_changed`, `changed_ranges`, `diff_stat` and the report with the original request.

Pass only accepted publication candidates to `complete`. An empty list, as above, does not undo direct edits in shared directories. Use isolated workspaces to review before merging. Workflows allow up to 500 tasks and 100 per phase. Set concurrency with `subagent.max_concurrency`.
