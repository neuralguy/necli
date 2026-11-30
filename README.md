# necli

[Русский](README.ru.md) | **English**

**necli** is a terminal AI agent for code and Word documents. Use one client across model providers, hand off changes between agents without touching your checkout, and follow the same terminal session from Telegram.

<img src="docs/img/1.jpg" width="800" />
<img src="docs/img/2.jpg" width="800" />
<img src="docs/img/3.jpg" width="800" />
<img src="docs/img/4.jpg" width="800" />

## Features

| Mechanism | How it works |
|---|---|
| Providers, models, and routers | Connect any provider and model that supports an OpenAI-compatible or Anthropic Messages API, or sign in to multiple ChatGPT accounts via OAuth, each with its own quotas and optional proxy. Routers can combine subscription and API models, try routes in order on failure, run them in parallel and keep the first usable response, or choose a model based on task complexity. |
| Agent, Plan, and Swarm modes | Agent executes tasks; Plan explores and plans without editing files or running shell commands. Swarm runs Python workflows with task dependencies, up to 100 tasks per run and 30 subagents in parallel. With Git worktree isolation enabled, selected changes are published only after a separate review of the combined result, leaving your checkout untouched. |
| Automatic review and repair | A separately configured mentor model can review completed work and send it back for fixes, up to a configurable round limit. |
| Telegram, HTTP server, and one-shot runs | Follow the same terminal session from Telegram or run the bot without a terminal via `necli tg`. Submit tasks and files, see live progress, answer questions, approve actions for chat-started tasks, and receive finished files. Use `necli serve` for an HTTP API with JSON and SSE responses, or `necli run` for one-off headless runs and CI. |
| Native DOCX tool | Create, inspect, and precisely edit local `.docx` files, including tables, charts, sections, and formulas, without rebuilding the whole document or calling a cloud Office API. |
| Skills, LSP, MCP, and plugins | Load reusable instructions as needed, connect language servers for diagnostics, and add external MCP tools over stdio or Streamable HTTP. Install plugins from local folders, Git repositories, or configured marketplaces. |
| Context management | Configure what repeated reads and old tool output to prune from model requests, and when to compress conversation history into a summary. Compression can run manually, automatically, or on the agent's initiative; the original history and active plan are preserved. |
| Customization | Customize light and dark themes, keyboard shortcuts, the status line, output detail, and interface language. Set your own prompts, subagent roles, tool permissions, and models for helper actions. |
| Cross-platform support | Run necli on Linux, Windows, and macOS with Python 3.10+. Some optional features, such as shell sandboxing, depend on the platform. |

## Install and run

Requires Python 3.10+. The installer supports Linux, macOS, and Windows and installs uv if needed

```bash
git clone https://github.com/neuralguy/necli.git
cd necli
python install.py
```

Use `python3 install.py` or `py install.py` if your system uses one of those names for Python. If the installer updates your PATH, open a new terminal. Run `necli cli` from any directory, `necli run "Your task"` for a headless run, or `necli --help` for all commands

## Documentation

See [DOCS.md](DOCS.md) for commands, configuration, and architecture
