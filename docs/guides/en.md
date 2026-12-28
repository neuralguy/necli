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

# models | Models and providers

The provider connects you to a service. The model handles your request. Set up one pair and try a short question before configuring routing.

## connect | Connect an account

Open `/api`. For ChatGPT, finish signing in through your browser within 30 minutes. To renew access without losing settings, select the existing account and choose **Sign in again**. For another service, enter its endpoint and a key if required.

Refresh the list in `/models` and select a model. Seeing a model in the catalog does not guarantee that your account can send it messages.

## routes | Choose a router

Combine models in `/models`. Sequential routing tries an alternative on failure or a slow start. Parallel routing uses the first usable response, but several providers may bill the same request. Automatic routing asks a helper or decision model to choose.

## tune | Settings and costs

Use `/params` for generation settings, `/prompts` for instructions and `/helpers` for auxiliary models. Run `/stats 7` to review token usage and costs over the last seven days.

# terminal | Terminal essentials

Choose a change you can verify in isolation. For example, ask the agent to add a test for empty input and run just that test.

## input | Files and commands

Include `@path` in a prompt to attach a file. Run `!git status` directly. **Ctrl+C** interrupts a task. **Ctrl+D** at an empty prompt exits. Customize shortcuts in `/keybinds`.

**Tab** cycles through Agent, Planning and Swarm. `/plan` only shows or hides the current plan. Inspect changes in `/git` before committing.

## history | Sessions and context

`/new` saves your conversation and starts another. `/branch` creates an independent copy. In `/sessions`, search titles, press **Ctrl+A** to change project scope or **Ctrl+P** to pin a session.

`/compress` shortens model context while keeping the full history. `/export` copies the conversation as Markdown, including tool data. Review it before sharing.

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

Pages start at 1. PDF previews do not require LibreOffice. Covering text with an overlay does not redact it. The built-in tool does not support OCR.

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

## output | Read the result

With `--json`, check `ok` and read `text` on success or `error` on failure. `--full-json` adds model responses and tool calls. Inspect the report before sharing. `--quiet` suppresses successful output.

Use `--api` and `--model` for one run. The overall `--timeout` includes waiting for background tasks.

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
