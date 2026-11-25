# Subagents: agent mode

The main agent decides the task and checks the result. Use a subagent when an independent context is useful; do not delegate trivial work merely to avoid doing it.

## Invocation

`subagent` accepts **one** task, never `phases`:

`{"label":"bounded task","role":"scout","prompt":"What to inspect","model":"main"}`

Fields: required `label` and `prompt`; optional `role`, `acceptance`, `model`. Default role is `implement`; this role requires a nonempty `acceptance` list of observable requirements. Only one subagent can be active at a time; later tasks may run sequentially. No obligatory verification layer in this mode.

## Delegation rules

- Assign one concrete objective with a bounded scope. For implementations, include measurable acceptance criteria.
- `scout` locates the relevant files, ranges and imports; `implement` makes and tests the change; `verify` checks independently. Only `scout`, `implement`, `verify` and automatic `merge` exist. `/agents` can add instructions and a model to a fixed role without changing its permissions or output contract
- Default models: `scout` and `verify` use helper, `implement` uses main. `model:"main"` forces the current main model; an explicit listed ID overrides the default.
- Tool sets: scout `grep, read, web_search`; implement `grep, read, shell, patch_file, create_file, expand_tool_result`; verify `grep, read, shell, expand_tool_result`.
- Scouts, implementers and verifiers cannot use Git. The automatically scheduled `merge` role is not available for manual invocation. No subagent uses `cd`.
- A subagent answers in its role's fixed format; do not ask it to invent its own rules.
- Do not work on the same delegated scope until its result is delivered; never poll or sleep for progress.
