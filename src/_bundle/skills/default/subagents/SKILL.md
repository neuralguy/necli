---
name: subagents
description: Cost-aware delegation with role-based routes, compact dependency handoffs, and independent verification. Load before spawning subagents
---

# Subagents

Use the smallest sufficient swarm. Each task has a fresh session and sees its own prompt plus dependency results, not the main conversation. Supply the original goal, acceptance criteria, known findings, write ownership, and required evidence

## Roles and routes

Optional task fields work in single `prompt`, `tasks[]`, and `phases[].tasks[]` forms

- `role=scout`: investigate only, normally through the helper route
- `role=implementer`: implement and add necessary regression tests, normally through helper
- `role=verifier`: independently inspect actual code and run checks, normally through current main
- `model_route=auto` or omitted: use the role mapping above. Without a role, preserve the legacy helper fallback
- `model_route=helper` or `main`: select a configured route without naming a model
- `model`: explicit manual model override
- `preset`: additional saved instructions from `.data/agents/`, optionally naming a model. A preset is not an execution role

Precedence: explicit task model > explicit preset model > explicit route > automatic role route > legacy fallback
An unavailable helper falls back to current main. Never infer model capability from its name or family

## Minimal workflow

- Known surface: Implement(helper) -> Verify(main), normally two sessions
- Unknown bounded issue: Scout(helper) -> Implement(helper) -> Verify(main), normally three sessions
- Large unknown task: one scout first, then proven independent implementers and one verifier depending on all of them
- Prefer one call for all stages whose shape is already known
- Use a scout-only first call when its findings are required to decide how many implementation tasks should exist or how they should be split
- Do not create multiple specialized scouts, test writers, static-analysis workers, or reviewers just for role coverage
- Do not delegate questions deterministic tools can answer more cheaply
- Use parallel implementers only with genuinely independent write surfaces. If files may overlap, use one implementer
- Concurrency limits are ceilings, not staffing targets

## Task shape and handoffs

Set `phase` (stage name) and `label` (short task name) for clear UI grouping
`depends_on` uses global 1-based task indices. Predecessor results are injected automatically. In `phases[]`, the previous phase is the default dependency
A runtime/API error skips descendants without model calls. Independent tasks continue

Do not redo a completed scout's exploration in implementers. PRIMARY and RELATED are a starting map, not a read sandbox. Additional files are allowed for concrete calls, interfaces, configuration, persistence, state, tests, or runtime dependencies

Scout reports should be roughly at most 6000 characters, implementer reports 4000, verifier reports 6000. These are prompt guidelines, not hard truncation limits

- Scout: `SCOUT: DONE | BLOCKED`, ROOT_CAUSE, PRIMARY, RELATED, FLOW, IMPLEMENTATION_HINT, VERIFY, UNCERTAINTIES
- Implementer: `IMPLEMENTATION: DONE | BLOCKED`, CHANGED, BEHAVIOR, VERIFICATION, EXTRA_FILES, RISKS
- Verifier: `VERDICT: PASS | FAIL | BLOCKED`, CHECKED, COMMANDS, FINDINGS. FAIL includes `FAILURE_CLASS: LOCAL | DESIGN` and exact evidence/required behavior. BLOCKED includes the actual BLOCKER

## Verification and corrections

The verifier is a fresh independent main-model session, never the implementation author. It checks real changed code and independently runs relevant checks. It does not modify or fix project files
Scout and verifier do not receive native patch_file, create_file, docx, or pptx tools. Shell remains available for inspection, tests, builds, and runtime checks, not source edits

Verifier PASS with adequate evidence and no infrastructure error is the final semantic code check. Main should not repeat the same review, reread the implementation, or run a third identical test
Main inspects code only for BLOCKED, contradictory evidence, or an explicitly escalated architectural decision

For LOCAL defects, send a cheap targeted implementer the original goal, prior handoff, and findings, then a fresh main verifier. Do not repeat reconnaissance
For DESIGN failures, use implementer `model_route=main`, then a fresh main verifier
Do not repeat fix loops indefinitely. After strong implementation fails strong verification again, return structured failure for a decision or BLOCKED
Targeted checks are the default. The verifier chooses broader checks only when warranted by the changed surface

## Coordination and isolation

After launch, leave delegated scope alone until results arrive. End the turn to wait for delivery. Never redo delegated work while waiting
Workers must never poll or sleep for peers. Express dependencies in the DAG
The dependency report is the main handoff. Read `progress.md` at most once when relevant, never poll it. Implementers may append genuinely needed shared contracts to `shared.md`, never overwrite it. Scout/verifier return findings rather than writing shared notes

Default `isolate=false` shares the working tree so sequential verification sees implementation changes
`isolate=true` remains a manual advanced mode: each task has its own worktree and branch, changes are auto-committed, but branches are NOT automatically merged or visible to other tasks. Use reported branch/SHA commands for manual integration. Existing stale branch cleanup is unchanged
