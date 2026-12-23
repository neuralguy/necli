# linux
```sh
curl -fsSL https://raw.githubusercontent.com/neuralguy/necli/main/install.sh | sh && export PATH="$HOME/.local/bin:$PATH"
```

# windows
```powershell
irm https://raw.githubusercontent.com/neuralguy/necli/main/install.ps1 | iex
```

# source
```sh
git clone https://github.com/neuralguy/necli.git
cd necli
cargo install --locked --path crates/necli
```

# launch
```sh
necli --help
necli cli --workdir .
```

# profile
```sh
NECLI_HOME="$HOME/.necli-dev" NECLI_LOG_DIR="$HOME/.necli-dev/logs" necli cli
```

# server
```sh
necli serve --host 127.0.0.1 --port 8080 --workdir .
```

# health
```sh
curl -sS http://127.0.0.1:8080/health
```

# telegram
```sh
necli tg --workdir .
```

# workflow
```rust
use necli::workflow::{Agent, Completion, Task, TaskStatus, Workflow, WorkflowError};

pub fn run(workflow: &Workflow) -> Result<Completion, WorkflowError> {
    let result = workflow.in_phase("review", "Inspect the project", |phase| {
        phase.run(Task::new(Agent::role("scout"), "tests", "List test entry points"))
    })?;
    if result.status != TaskStatus::Ok {
        return Err(WorkflowError::Failed(result.error.unwrap_or(result.report)));
    }
    Ok(workflow.complete(&[], result.report))
}
```

# stream
```sh
curl -N http://127.0.0.1:8080/run \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $NECLI_SERVE_TOKEN" \
  -d '{"prompt":"List project files","stream":true}'
```

# checks
```sh
cargo tree --locked -p necli-terminal --depth 1
cargo check --locked -p necli
cargo test --locked -p necli-application --lib
cargo test --locked -p necli --lib
```

# theme
```toml
[animation]
max_fps = 30

[statusline]
git = true
context = true
```
