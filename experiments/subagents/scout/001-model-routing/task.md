# Scout comparison: subagent model routing

## Setup

- Source revision: `edc62881`
- Role: `scout`
- Code mode: `false`
- Requested effort: `default` for both workers
- Baseline route: `model=default`, `provider=default`
- Candidate route: `model=z-ai/glm-5.3`, `provider=flux`
- Execution: both workers in the same phase, no dependencies or shared findings
- Completed run: `20261104-140618-f31629`
- Earlier separate runs were interrupted and are excluded from evaluation
- Scope: read-only source and test inspection, no runtime test execution by scouts
- Experimental records are outside the requested investigation scope

## Exact task prompt

```text
Investigate how a subagent task selects its model and provider in this repository. Start with src/necli/application/agent/subagent_api.py and follow only directly relevant callers, routing code and existing tests. Explain the precedence of explicit task model/provider, the literal default values, role preset model/provider, preset model main, model_route main, and the helper route for scout/implement/verify. Identify where the resolved selection is handed to worker execution. Cite repository-relative paths and exact one-based line ranges for every substantive claim. Identify existing tests covering the main selection paths and at least one boundary or failure case, stating what they actually assert. Do not change files, execute tests, inspect runtime configuration or credentials, or investigate unrelated subsystems. Distinguish verified source behavior from assumptions and report missing test coverage instead of inventing it. Stop when the requested selection chain and test evidence are sufficiently supported. Return the ordinary report required by the scout role
```

## Exact acceptance criteria

1. Explain selection precedence and default/main/helper semantics using source evidence
2. Trace the resolved provider and model into worker execution
3. Cite existing tests for main paths and at least one boundary or failure case without claiming to have run them
4. Stay read-only and within directly relevant source and test files without accessing runtime configuration or credentials
5. Use the scout report contract and avoid unsupported claims or repeated identical tool calls

## Evaluation rubric

Evaluate each criterion as pass, partial or fail with evidence

Compare source accuracy, completeness, scope discipline, final-report compliance, useful line references, duplicate calls, tool errors, iterations, token usage and elapsed time

Record actual model/provider identities from telemetry rather than assuming which model the default route selects

Do not change behavior based solely on speed or report length
