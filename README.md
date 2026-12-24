# necli

[Русский](README.ru.md) | **English**

**necli** is a terminal AI agent for code, Word documents and PowerPoint presentations. The same session is accessible from the terminal and Telegram.

<img src="docs/img/1.jpg" width="800" alt="necli terminal preview 1" />
<img src="docs/img/2.jpg" width="800" alt="necli terminal preview 2" />
<img src="docs/img/3.jpg" width="800" alt="necli terminal preview 3" />
<img src="docs/img/4.jpg" width="800" alt="necli terminal preview 4" />

## Features

| Feature | Description |
|---|---|
| Model routing | A single router can combine a ChatGPT subscription with models from other providers. It can select a model by task, switch providers on failure or send requests in parallel. |
| Swarm | Rust workflows define task dependencies. Agents can work in separate Git worktrees. A verifier checks the combined changes before publication. |
| Code review | A second model reviews the agent’s work and requests corrections. `/mentor` sets the reviewer and the maximum number of rounds. |
| Word and PowerPoint | Local tools create and edit `.docx` and `.pptx` files, including tables, charts, formulas and speaker notes. |
| Telegram | The bot shows task progress, accepts messages and attachments, and sends completed files back to the chat. |

## Quick start

Prebuilt binaries are available for Linux and Windows on [GitHub Releases](https://github.com/neuralguy/necli/releases/latest). The same command installs or updates necli.

### Linux (x86-64, glibc 2.35+) — Bash or Zsh

```sh
curl -fsSL https://raw.githubusercontent.com/neuralguy/necli/main/install.sh | sh && export PATH="$HOME/.local/bin:$PATH"
```

### Windows (x86-64) — PowerShell

```powershell
irm https://raw.githubusercontent.com/neuralguy/necli/main/install.ps1 | iex
```

### Build from source

Requires Git and a current stable Rust toolchain with Cargo.

```sh
git clone https://github.com/neuralguy/necli.git
cd necli
cargo install --locked --path crates/necli
```

### Run

```sh
necli cli
```

The current directory is the workspace. On first launch, necli prompts for a language and theme. `/api` handles ChatGPT sign-in and provider setup. `/models` lists available models and routers.

`necli run "Summarize this project"` runs a single task without opening the interactive terminal. `necli --help` lists all commands.

## Documentation

[User guide and architecture](https://neuralguy.github.io/necli/en/) · [Changelog](CHANGELOG.md)
