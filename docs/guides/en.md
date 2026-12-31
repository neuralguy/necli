# start | Quick start

NeCLI is a terminal AI agent that reads code, edits files and runs checks. Start with a question about your project before allowing any changes.

## linux | Linux · x86-64

Use Bash or Zsh with glibc 2.35 or later. This installs the executable in `~/.local/bin` and adds that directory to the current shell’s `PATH`.

[Install on Linux](../examples.md#linux)

## windows | Windows · x86-64

Open PowerShell. The installer adds `%LOCALAPPDATA%\Programs\NeCLI` to your user `Path`.

[Install on Windows](../examples.md#windows)

## first | Your first task

Open a terminal in your project. The first command lists entry points. The second opens the chat.

[Launch](../examples.md#launch)

1. Pick a language and theme. For a practice session without a model, open `/help` and press **1**.
2. Open `/api` to sign in with ChatGPT or add a provider. Select a model in `/models`.
3. Press **Tab** until you reach read-only Planning mode. Ask:

> Where does the application start? Show the file path and explain how to run a single test.

Compare the answer with the file. Switch to Agent mode when you want to make changes.

## update | Updates and source builds

Close running instances, repeat the install command and reopen NeCLI. Building from source requires Git, stable Rust, Cargo and a system linker.

[Build from source](../examples.md#source)

Download **NeCLI IDE 0.0.1 Beta** separately from [GitHub Releases](https://github.com/neuralguy/necli/releases/latest) for Windows or Linux x86_64. Windows requires WebView2. Linux requires GTK 3, WebKitGTK 4.1 and libxdo. Run `chmod +x necli-ide-0.0.1-beta-linux-x86_64` on Linux before launching it. With Deno 2.7+ and the Tauri 2 system dependencies, run `cargo run --locked -p necli-ide -- .` to open the current folder. Editing works without a model. Only trust projects whose commands you are prepared to run locally.

Use Ctrl+P to open a file, Ctrl+B to toggle the explorer and Ctrl+J to toggle the output and terminal panel. Ctrl+L opens chat alongside your code. Enter sends the request and Shift+Enter inserts a new line. Click **necli** at the top left to open another folder, session history, Studio or Swarm. Ctrl+, opens settings. Ctrl+Shift+P opens the command palette. Chat treats a leading slash as ordinary text. Use `@` to add files or directories, `@all` for the project overview and `!command` to run a local check without sending it to a model. Paste an image or configure Groq dictation in the model settings.

Click the model below the chat input to expand providers or search by both provider and model. This choice only affects the current window. To change the shared default, use **Settings → Models and API → Default model**. In either list, the pin button and Ctrl+P pin or unpin a provider and model pair in the shared profile without switching to it.

Open **Statistics** in the right panel for the selected model's context limit, token usage, cache hit rate and estimated session cost. Session totals include subagents. Expand the latest request to see its usage separately. **Costs by session** opens Studio.

Use session history to search, pin, rename or branch conversations. Use the command palette to compress history and the agent settings to configure reviews. Ctrl+Shift+G opens Git with file and folder selection, stash, commit history and reset. Change shortcuts and switch the interface language in the editor settings without restarting. The selection is saved in the shared profile. You can reopen a project with `necli-ide /path/to/project --resume SESSION_ID` and select a configured model with `--api PROVIDER --model MODEL`.

Click the gear in the top bar or press Ctrl + comma to open settings. Ctrl+F focuses the global settings search. Try `font size`, `api key` or `shell permissions`. Use the tabs to narrow the results to a section. Left and Right cycle between focused tabs. Edit values in place or use the arrow keys and Enter to focus a control. Esc clears the query first, then returns to your previous view.

**Editor** lets you change the language and diff layout and preview the theme, code font size, tab width and line wrapping. **Проект и панели** holds the F5 check command and panel reset. **Модели и API** lets you select a model for this window or connect a provider. In **Агент и Swarm**, select the next request mode and the profile-wide limit on parallel subagents. In **Инструменты и права**, switches change the tools available in the profile and adjacent dropdowns set permissions for a session, this window or the shared profile. A tool prompt can also allow one call. In **MCP и LSP**, inspect server status and start integrations in a trusted project. Opening settings does not start them. In **Telegram**, manage bots, connections, silent mode and whether to send tool results before the final reply.

Expand a tool in the chat to see its arguments, output and changes. Click a worker to open its own live log, then use the arrow to return to the conversation. Open the run title to search the team by name, phase or status and inspect dependencies in Swarm.

Select **Следить** in the chat or in a worker log to follow that agent in the editor. File operations open a text preview at the reported line. Isolated worktrees appear in a separate read-only tab. Once a run ends, file links open the project version instead. Press Esc, open a different file or start editing to stop following.

# models | Models and providers

The provider connects you to a service. The model handles your request. Set up one pair and try a short question before configuring routing.

## connect | Connect an account

Open `/api`. For ChatGPT, finish signing in through your browser within 30 minutes. To renew access without losing settings, select the existing account and choose **Sign in again**. For another service, enter its endpoint and a key if required.

Refresh the list in `/models` and select a model. Seeing a model in the catalog does not guarantee that your account can send it messages.

## routes | Choose a router

Combine models in `/models`. Sequential routing tries an alternative on failure or a slow start. Parallel routing uses the first usable response, but several providers may bill the same request. Automatic routing asks a helper or decision model to choose.

## tune | Settings and costs

Use `/params` for generation settings, `/prompts` for instructions and `/helpers` for auxiliary models. Open `/stats` for a full-screen session overview. Use **1–4** to switch between overview, turns, models and history. **Enter** opens details and **Esc** goes back. `/stats 7` opens the last seven days directly. In history, **P** changes the period and **G** changes the chart metric. In Telegram, open `/status` and tap **Statistics** to browse the same sections without leaving the message.

# terminal | Terminal essentials

Choose a change you can verify in isolation. For example, ask the agent to add a test for empty input and run just that test.

## input | Files and commands

Include `@path` in a prompt to attach a file. Run `!git status` directly. **Ctrl+C** interrupts a task. **Ctrl+D** clears a draft. At an empty prompt, press **Ctrl+D** twice within three seconds to exit. Customize shortcuts in `/keybinds`.

**Tab** cycles through Agent, Planning and Swarm. `/plan` only shows or hides the current plan. Inspect changes in `/git` before committing.

## history | Sessions and context

`/new` saves your conversation and starts another. `/branch` creates an independent copy. In `/sessions`, search titles, press **Ctrl+A** to change project scope or **Ctrl+P** to pin a session.

`/compress` shortens model context while keeping the full history. `/export` copies the conversation as Markdown, including tool data and full compression summaries. Review it before sharing.

## look | Language and appearance

Change the terminal language with `/lang`, theme, notifications and reply infographics with `/ui`, and model, Git and context indicators with `/statusline`. The last option in `/ui`, **Minimal mode**, enables short summaries of tool calls and is off by default. Open `/help` and press **Tab** for the command reference.

# access | Tools and permissions

If the agent cannot write a file, check whether the tool is enabled, whether the action is allowed and whether the directory is accessible. These are separate settings.

## review | Review a request

Check `/tools` for enabled tools and `/permissions` for saved decisions. Scroll the preview with **PgUp/PgDn**. Press **Tab** to expand it and again to return to the choices.

One-time approval covers only the displayed call. Longer approvals also apply to other calls to that tool within the chosen scope.

## sandbox | Limit directories

`/sandbox` controls accessible directories. Approving a write does not extend that list. Restricted shell execution requires Linux and Bubblewrap. Do not use `--allow-all` to fix a path issue: it skips confirmations for the whole invocation.

## extensions | Connect services

Choose search providers and keys in `/web`. Install a language server and configure `/lsp` for diagnostics. Add external servers in `/mcp`. Review plugin sources before enabling them in `/plugin`.

# files | Word, PDF and slides

Name the source, the section to change, a separate output file and a check. Open `/skills` to inspect available skills.

## word | Edit a Word table

> Recalculate totals in the second table of report.docx. Save as revised.docx, reopen the copy and compare the totals with the source rows.

## pdf | Assemble a PDF

> Save pages 4 and 2 of report.pdf in that order as selection.pdf. Validate the structure and show both pages.

Pages start at 1. Preview several pages in a single PNG or zoom into a region without LibreOffice. For scans, request OCR with locally installed Tesseract language data. An overlay or crop does not remove text. Redaction creates a separate image-only PDF. Review every affected region before sharing

## slides | Check a presentation

> Change the title of slide 3 in deck.pptx to “Launch plan”. Save as launch.pptx, validate the file and preview that slide.

Exporting PPTX to PDF requires LibreOffice.

# agents | Agents and Swarm

Use a reviewer to check one change independently. Choose Swarm when several related tasks need to run in a particular order.

## mentor | Set up a review

In `/agents`, configure roles, models and tools. Use `/mentor` to select a reviewer and cap correction rounds. Give a testable criterion such as “Check that empty input returns an error instead of panicking.”

## workflow | Run a Rust workflow

Save a reviewed workflow as `.necli/workflow/review.rs`. Put `rustc` in an absolute directory on `PATH` or set `NECLI_RUSTC` to its absolute path. A prebuilt `.workflow` does not need a compiler.

Press **Tab** to select Swarm and ask it to run `review.rs`. Only approve trusted code: it runs with your OS permissions. Choose isolated workspaces to review changes before merging. Changes in a shared workspace are not rolled back automatically.

# run | Scripts and CI

`necli run` executes a single task without opening a menu. Configure a model and permissions in the same profile the script will use.

## prompt | Supply a prompt

The first command sets a timeout in seconds. The second pipes only staged changes to standard input.

```sh
necli run --workdir . --timeout 120 "Explain how to run the tests"
git diff --cached | necli run --json "Check this diff for regressions"
```

Redirected stdin is read as UTF-8 through EOF, even with a prompt argument. Whitespace is preserved. Use `--no-stdin` if the parent process keeps an unused pipe open. `--timeout` covers stdin, synchronous hooks, the model and background work. Zero disables it.

Use `--api` and `--model` to select a configured provider and model for this run, or `--base-url` with `--model` for an OpenAI-compatible endpoint. `--key` overrides `NECLI_API_KEY`. These overrides and the run plan are not saved. Interactive prompts are unavailable.

## output | Read the result

With `--json`, check `ok` and read `text` on success or `error` on failure, including argument errors. `--full-json` adds model responses, tools and token counts. Worker entries include `worker` with the run ID, one-based index and model. A background shell command has one entry with its final output and exit code when available. Execution errors retain the report collected so far. Inspect it before sharing.

`--quiet` suppresses successful output in all formats. Check the process exit code: `0` for success, `2` for invalid input or configuration, `1` for execution, timeout or output errors, `130` for Ctrl+C and `143` for SIGTERM on Unix.

# api | HTTP API

`necli serve` accepts tasks over HTTP and returns JSON or server-sent events (SSE). Each request starts a new conversation, but all requests share the workspace files.

## serve | Start the server

Run the server in your workspace with a configured model. Check availability from a second terminal.

[Start](../examples.md#server)

[Check](../examples.md#health)

`{"ok":true}` from `GET /health` confirms that the server is reachable, not that the model works.

## request | Send a request

```sh
curl -sS http://127.0.0.1:8080/run \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Explain this project layout"}'
```

`POST /run` accepts a nonempty `prompt` string and an optional `stream` boolean. Other fields are rejected. For SSE, add `"stream":true` to the object and use `curl -N`. Wait for the final `result` or `error` event.

## auth | Control access

Outside loopback, set `NECLI_SERVE_TOKEN` or `--token`. When enabled, send `Authorization: Bearer <token>`. This is not your provider key. Requests cannot answer interactive prompts, so configure narrow permissions in advance.

# telegram | Telegram

Connect a bot to the open terminal to continue a conversation from your phone, or run the bot as a separate process.

## bridge | Connect to the terminal

Open `/tg`, enter the bot token, allow only the intended chat IDs and connect. Send `/start` in Telegram. `/control` gives screen, mouse and keyboard access only while connected to the terminal.

## standalone | Run without the terminal

Check the saved model and disconnect the bot from any other process first. Use the same `NECLI_HOME` for processes sharing a bot pool.

[Launch](../examples.md#telegram)

## attachments | Send a file

Documents are saved as session attachments and passed to the agent by path. Photos are sent as images. Voice transcription needs Groq. If the bot is silent, check the chat ID, bot ownership and `/proxy`.

# faq | Troubleshooting

Open `/help` and choose **6**. Check local settings before replacing keys or reinstalling the application.

## path | Command not found

Run `type -a necli` in Bash or Zsh, or `Get-Command necli -All` in PowerShell. If an old version starts after an update, check `PATH` order, shell functions and aliases. Open a new terminal.

## account | Model not responding

Check the active account in `/api`, model in `/models` and proxy in `/proxy`. Where available, **T** in `/help` diagnostics requests the model list. Follow up with a short chat message.

## profile | Missing conversations

`--workdir` changes the project, not the profile. Press **Ctrl+A** in `/sessions`. Check `NECLI_HOME`: without it, installed copies normally use `~/.necli/`, while development builds use `.data/` in the checkout.

For a separate profile and log directory on Linux:

[Launch separately](../examples.md#profile)

Before a backup, stop all clients and copy the whole profile, including `sessions/sessions.sqlite3`, WAL files and attachments. The profile contains credentials. Keep it out of Git.
