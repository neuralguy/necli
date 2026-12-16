# necli

[Русский](README.ru.md) | **English**

**necli** is a terminal AI agent for code and Word documents. Use one client across model providers, hand off changes between agents without touching your checkout, and follow the same terminal session from Telegram.

<img src="docs/img/1.jpg" width="800" />
<img src="docs/img/2.jpg" width="800" />
<img src="docs/img/3.jpg" width="800" />
<img src="docs/img/4.jpg" width="800" />

## Features

| What sets necli apart | Why it matters |
|---|---|
| Cross-provider model routing | Put a ChatGPT subscription and API models in the same router. Pick a model by task complexity, reuse the last working route with circular fallback on failures or slow starts, or run candidates in parallel and keep the first usable response. |
| Swarm with verified handoffs | Define task dependencies in Python and run implementations in separate Git worktrees. Only selected changes are combined and published after a separate verifier checks the combined result. The workflow leaves your checkout untouched. |
| Automatic review and repair | A separately configured mentor model can review completed work and send it back for fixes, up to a configurable round limit. No need to run each review round by hand. |
| Native Word editing | Create or update `.docx` files locally, including tables, charts, and formulas. Edit existing content without rebuilding the whole document or calling a cloud Office API. |
| A live Telegram bridge | The bot shows progress from the running terminal session, not just the final reply. Submit tasks and files from your phone, approve actions for chat-started tasks, and receive the finished files in the same chat. |

## Install and run

Requires Python 3.10+. The installer supports Linux, macOS, and Windows and installs uv if needed

```bash
git clone https://github.com/neuralguy/necli.git
cd necli
python install.py
```

Use `python3 install.py` or `py install.py` if your system uses one of those names for Python. If the installer updates your PATH, open a new terminal. Run `necli cli` from any directory, `necli run "Your task"` for a headless run, or `necli --help` for all commands

On first launch, choose a language and theme. The three built-in themes (`necli`, `moss-paper`, and `observatory`) each offer dark and light variants in `/ui`. Sign in with ChatGPT or add a provider in `/api`, then select a model in `/models`

Ask the agent to design a custom Necli theme, for example: “Make a theme inspired by an old observatory.” The built-in `theme-design` skill creates dark and light variants for the full terminal interface.

## Documentation

See [DOCS.md](DOCS.md) for commands, configuration, and architecture
