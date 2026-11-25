# Scout model-routing comparison

## Execution

- Date: 2026-11-04
- Source revision: `edc62881`
- Completed run: `20261104-140618-f31629`
- Both tasks were submitted together in one phase with identical prompts and acceptance criteria
- Role: `scout`, code mode: `false`, requested effort: `default`
- No dependencies or shared worker findings
- Earlier separate runs `20261104-140436-327fcc` and `20261104-140534-a3481d` were interrupted and excluded
- No application code, role prompts or model settings were changed

## Results

| Observation | Baseline | Candidate |
| --- | --- | --- |
| Requested model/provider | default/default | z-ai/glm-5.3/flux |
| Reported model label | gpt-6-luna | z-ai/glm-5.3 |
| Status | ok | ok |
| Iterations | 10 | 44 |
| Elapsed seconds | 62.448 | 214.038 |
| Reported changed files | none | none |

The candidate used 4.4 times as many iterations and approximately 3.43 times the elapsed time in this observation, not a statistically reliable ranking

The actual baseline provider ID and effective role effort are not established by the summarized result fields, so they are not inferred from the model label

## Acceptance evaluation

| Criterion | Baseline | Candidate |
| --- | --- | --- |
| Selection precedence and default/main/helper semantics | Partial: correct resolver chain, but does not explain validation and main fallback inside ModelRouteResolver | Partial: broader explanation, but incorrectly says the merge worker always reaches the main-role gate |
| Resolved pair reaches worker execution | Pass: traces resolver, runner construction, stored fields and model_access.request | Pass: same chain plus tool labels and orchestrator callers |
| Existing tests and at least one boundary case | Pass: identifies selection tests and wall-budget boundary without claiming execution | Partial: identifies more tests, but overstates mocked evidence as end-to-end and corrupts one exact assertion |
| Read-only and relevant scope | Reported changed files are empty, no config access is established by reviewed evidence | Reported changed files are empty, but extra searches support broader absence claims rather than the requested selection chain |
| Report contract, supported claims and no duplicate calls | Partial: FINDINGS report accepted, but malformed empty-string quotation | Partial: FINDINGS report accepted, but unsupported universal wording and inaccurate protocol quotation |

No exhaustive duplicate-call, tool-error or token-count totals are claimed here because the retained tasks inspection was truncated before all telemetry could be reviewed

## Source checks performed by the main agent

The resolver precedence was checked against `src/necli/application/agent/subagent_api.py:150-226`, the tool selection boundary against `src/necli/infrastructure/tools/subagent.py:89-136`, and helper validation/fallback against `src/necli/application/model_routes.py:20-45`

Test descriptions were checked against `tests/agent/subagents/test_injected_boundaries.py:234-271`, `tests/commands/test_subagent_model_routing_e2e.py:15-156`, `tests/tools/test_stage10_5_builtin_injection.py:62-109`, `tests/agent/subagents/test_automatic_checks.py:50-121`, and `tests/apis/test_model_route_resolution.py:100-149`

### Baseline findings

- Correctly explains explicit task selection, literal default normalization, preset selection and main/helper precedence
- Correctly limits coverage claims to the cited tests rather than declaring repository-wide absence
- Does not explain how a missing, disabled or stale helper route falls back to main, although this is an important default-selection detail
- Reproduces the wall-budget return tuple with a malformed empty-string quotation rather than the exact source value
- Starts by reading the first 400 lines of the entry module, which includes substantial material outside the selection functions

### Candidate findings

- Adds useful detail about helper-route validation, task-spec defaults and selection handoffs
- Incorrectly says the merge worker always falls to the main side of the role gate. The orchestrator supplies preset model/provider at `src/necli/application/agent/subagents/orchestrator.py:372-382`, and a requested preset model returns before that gate at `src/necli/application/agent/subagent_api.py:204-218`. The candidate itself cites the counterexample test at `tests/agent/subagents/test_automatic_checks.py:113-121`
- Quotes the model-label assertion as `model_labels == ("shared",")`, but the actual assertion is `event.model_labels == ("shared",)` at `tests/tools/test_stage10_5_builtin_injection.py:77`
- Calls the monkeypatched runner test end-to-end evidence. It establishes orchestration-to-runner assignment, not real provider HTTP behavior. The separate subprocess/HTTP routing test is the stronger boundary test
- Treats repository search results as proof that model_route is always None in practice. That universal conclusion is stronger than a bounded source inspection warrants
- Describes the final fallback query as raw/verbatim even though it is stripped at `src/necli/application/agent/subagent_api.py:160`
- Performs more investigation and produces a longer report, but additional breadth introduces errors rather than uniformly improving confidence

## Optimization hypotheses for a subsequent controlled run

Do not change production behavior based on this single observation

- Prefer a stopping condition based on the requested chain and enough representative test evidence, not proving repository-wide absence
- Distinguish direct source evidence, mock-based integration evidence and real process/HTTP evidence
- Check universal words such as always against earlier returns and the report's own counterexamples
- Quote protocol values exactly or describe them without constructing a pseudo-exact quotation
- Locate relevant definitions before reading broad entry-module ranges
- Compare any revised scout instructions on both this task and another held-out task, with both models launched in the same phase

## Raw runtime artifacts

The following exact worker outputs remain in the local runtime store and are not copied or rewritten in this tracked evaluation

- Baseline: `.data/subagents/20261104-140618-f31629/results/1.md`
- Candidate: `.data/subagents/20261104-140618-f31629/results/2.md`
- Combined reports: `.data/subagents/20261104-140618-f31629/progress.md`

These runtime paths are local evidence, not portable repository artifacts

## Verification and documentation

Both live workers completed with status ok. Their reports were checked against the source ranges listed above. Automated tests were not executed because only experiment documentation changed, and reading test source is not reported as executing tests

README.md, DOCS.md and the supplied AGENTS.md were reviewed for affected behavior. Existing help behavior is unchanged. No commands, configuration, architecture or runtime behavior changed, so product documentation does not need an update
