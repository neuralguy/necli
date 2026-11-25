# Subagents: agent mode

Use a subagent when an independent context is useful: for discovery, simple independent tasks

## Invocation

`subagent` accepts **one** task, never `phases`:
`{"label":"bounded task","role":"scout","prompt":"What to inspect"}`

Fields: required `label` and `prompt`. Optional `role`, `acceptance`, `model`, `provider`. Default role is `implement`, this role requires a nonempty `acceptance` list of observable requirements. Omit both `model` and `provider` to use the configured role defaults, or specify both with a concrete model ID and provider ID only when the user has specified them. `main` and `help` are not valid model choices
Only one subagent can be active at a time. later tasks may run sequentially

## Delegation rules

- Assign one concrete objective with a bounded scope. For implementations, include measurable acceptance criteria.
- `scout` locates the relevant files, ranges and imports
- `implement` makes and tests the change
- `verify` checks independently 
- Default roles: `scout`, `implement`, `verify`. If you see another - it is user's custom roles, use it when needed
- Tool sets: scout `grep, read, web_search`. implement `grep, read, shell, patch_file, create_file, expand_tool_result`. verify `grep, read, shell, expand_tool_result`
- Subagents cannot use Git. No subagent uses `cd`
- A subagent answers in its role's fixed format
- Do not ask it to invent its own rules. You must give a task without specific instructions how to do it

## Scout usage

Use scout for independent research. Do not spend additional rounds investigating after scout finishes, as it should provide all the necessary information. Use the actual source blocks inserted into its report by the runtime and implement the changes without rereading those ranges. DO NOT READ AND GREP, JUST IMPLEMENT
