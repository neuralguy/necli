# Subagents: agent mode

Use a subagent when an independent context is useful: for discovery, simple independent tasks

## Invocation

`subagent` accepts **one** task, never `phases`:
`{"label":"bounded task","role":"scout","prompt":"What to inspect","model":"default","provider":"default"}`

Always specify `label`, `prompt`, `model` and `provider`. Optional fields are `role`, `acceptance`, `effort` and `code`. User role names from `/agents` inherit a scout, implement or verify contract. Task effort overrides role effort and accepts `default`, `low`, `medium`, `high`, `xhigh` or `max`. Default uses role settings and otherwise omits effort from provider requests. Default role is `implement`, this role requires a nonempty `acceptance` list of observable requirements. Use `"model":"default","provider":"default"` to select the configured role profile, then the role's default route. Scout, implement and verify default to helper, falling back to main when helper is unavailable. Automatic merge defaults to main. Specify a concrete model ID and provider ID only when the user has specified them. Never mix default and concrete IDs. `main` and `help` are not valid task model choices
Only one subagent can be active at a time. later tasks may run sequentially

## Delegation rules

- Assign one concrete objective with a bounded scope. For implementations, include measurable acceptance criteria.
- `scout` researches a question or gathers source context, depending on `code`
- `implement` makes and tests the change
- `verify` checks independently
- Scout-only research does not require `verify`. Read the scout findings directly without scheduling a verifier
- Default roles: `scout`, `implement`, `verify`. If you see another - it is user's custom roles, use it when needed
- Default tool sets: scout `grep, read, web_search`. implement `grep, read, shell, patch_file, create_file, expand_tool_result`. verify `grep, read, shell, expand_tool_result`. Each role's configured tool selection in `/agents` overrides these defaults
- Subagents cannot use Git. No subagent uses `cd`
- A subagent answers in its role's fixed format
- Do not ask it to invent its own rules. You must give a task without specific instructions how to do it

## Scout usage

Use scout for independent research. The optional boolean `code` defaults to `false` and also applies to user roles based on scout

- Use `code:false` to get a detailed textual answer to a question, with only FINDINGS required and without unnecessary source code
- Use `code:true` to get all source code needed for an implementation task, including related tests and imports. FINDINGS stays brief (at most five sentences), followed by CODE and IMPORTS. The runtime expands source ranges into actual code blocks

When using `code:true`, implement from the supplied source blocks without rereading those ranges or repeating the investigation
