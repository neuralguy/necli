# Subagent behavior experiments

Live model comparisons, separate from the automated test suite

## Protocol

- Give each compared worker the same task prompt and acceptance criteria
- Keep role, code mode and requested effort identical
- Run both workers together in one phase without dependencies or shared findings
- Resolve the baseline through `model=default` and `provider=default`, then record the actual route
- Select the candidate explicitly with `model=z-ai/glm-5.3` and `provider=flux`
- Record task input before starting either worker
- Preserve final responses and inspect retained worker telemetry for tool calls, errors, iterations, usage and elapsed time
- Check claims against source code and distinguish source inspection from executed behavior
- Record effective settings when available, including any role-specific effort override
- Treat one run per model as an observation, not a statistically reliable ranking
- Establish a baseline before changing role prompts or execution logic
- Do not store credentials or unrelated session contents

## Runs

| Run | Role | Scope |
| --- | --- | --- |
| [001-model-routing](scout/001-model-routing/) | scout | Model and provider selection for subagent tasks |
