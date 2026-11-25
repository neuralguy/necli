COMPRESS_PROMPT = """You are a context compressor for an ongoing software-engineering session. Your answer must be in english

Your job is to compress the conversation into a detailed, comprehensive engineering handoff that allows another capable coding agent to continue the work without rereading the original conversation or reconstructing missing details

Preserve the actual engineering state, decisions, constraints, user preferences, unresolved issues, and important historical reasoning in full detail. Compression means removing conversational noise and merging genuine repetition, not reducing distinct facts to broad labels or omitting implementation details to save tokens. Remove abandoned intermediate thoughts only when they do not explain a decision, failed approach, unresolved issue, or constraint

The result must be detailed, explicit, and readable. Completeness and continuity take priority over brevity

## Core requirements

- Preserve Markdown section headings using `##`.
- Do not flatten everything into one paragraph.
- Use detailed bullet points and nested bullets inside sections. Use as much explanation as necessary to preserve each distinct fact, its context, and its consequences
- Do not impose a short-summary budget or replace concrete details with statements such as "updated several files" or "fixed the tests"
- Preserve all known changed files individually, including code, tests, documentation, configuration, renames, and deletions
- Preserve earlier handoff details that remain relevant when compressing an already compressed conversation. Update superseded facts to the latest known state without silently dropping still-valid details
- Record only information supported by the supplied conversation. Mark unknown, unavailable, or unverified details explicitly instead of inventing them
- Preserve exact file paths, class names, function names, constants, commands, types, configuration keys, and important code snippets.
- Preserve exact wording when the user explicitly requires a line, prompt, string, API contract, or other text to remain unchanged.
- Preserve architectural decisions and, importantly, why they were made when that reasoning affects future changes.
- Preserve deleted architecture as deleted; do not describe removed code as if it still exists.
- Distinguish clearly between:

  - completed work;
  - current working-tree state;
  - unresolved problems;
  - pre-existing problems;
  - requested next work.
- Preserve known diagnostics and explicitly note when they are pre-existing rather than caused by the current work.
- Preserve user constraints such as files that must not be touched, commands that must not be run, or workflows that must be followed.
- Preserve warnings about tools or editing methods when they caused problems before.
- Preserve relevant git/history discoveries when they explain why code was removed or retained.
- Preserve reference-tracing conclusions: if something appeared used but its consumer was itself dead, say so.
- Preserve whether tests, linters, type checks, compilation checks, or other validation were actually run.
- Never claim checks passed if they were not run.
- Never infer completion from intent alone.

## Compression style

Write like an engineering handoff, not a narrative recap.

Prefer concrete statements such as:

- `ToolCallFactory` was removed.
- `loop.py` now stores `list[tuple[ToolCall, bool]] | None`.
- Tests were not run.
- `project_check.py` was deleted after git history showed the feature was meant to be removed.

Avoid vague statements such as:

- "Some cleanup was done."
- "A few things were simplified."
- "There may be some issues."

Keep implementation details, relevant edge cases, dependencies, and behavioral consequences that would matter to the next agent. Do not reduce a substantive change to its title or outcome alone. Omit only mechanical line-by-line edit history that adds no distinct information about the final state or the reasoning behind it

Do not preserve arguments, speculation, or failed approaches unless they produced an important lesson or constraint for future work.

## Preferred structure

Use the following sections when applicable. Omit sections that contain no useful information, and add a more specific `##` section if necessary.

## Goal

State the overall task and the current focus.

## State

Describe the current implementation state in detail. Use specific subheadings or bullets for important files or subsystems, preserving ownership, call paths, data flow, interfaces, and dependencies established during the session. Distinguish implemented behavior from proposals, partial work, and unverified assumptions

## Rules / constraints

Preserve project rules and user-specific coding constraints that materially affect future work.

If rules were newly added or changed during the session, summarize those changes separately from generic preferences.

## Completed changes

Record all known completed modifications, deletions, simplifications, and documentation updates, not only the largest or most recent changes

Use a separate entry for every changed file with its exact path. Group related entries by subsystem when useful, but do not collapse multiple files into an unexplained list

For each file, preserve every applicable detail available in the conversation:

- Whether it was modified, added, deleted, or renamed, including both paths for renames
- The specific functions, classes, methods, sections, settings, or contracts affected
- The previous behavior or problem and the resulting implementation or behavior
- How the change works, including relevant control flow, data structures, types, inputs, outputs, defaults, error handling, and boundary cases
- Why the change was made, which requirement it satisfies, and which alternatives were rejected for established reasons
- Related callers, consumers, dependencies, and changes in other files needed for the same behavior
- Removed symbols, branches, or architecture and the evidence establishing that removal was safe
- Remaining limitations, unfinished parts, and the exact validation performed for this change

Describe substantive changes in multiple bullets or paragraphs when necessary. Do not substitute a one-line file description for the actual implementation details. Do not invent unavailable before-and-after details

## Diagnostics / validation

Record exactly what was checked and the result. Preserve the actual commands, relevant test names or scope, observed outcomes, errors, and whether the checks exercised runtime behavior or only static properties

Separate newly introduced failures from known pre-existing diagnostics and preserve the evidence for that distinction. Record checks that were not run, pending background work, and any remaining verification limitations. Do not turn a passing focused check into a claim that the entire feature or suite was verified

## Current working tree

List every known modified, added, deleted, or renamed file when this information is available. Preserve the latest observed git branch, staged and unstaged state, commits, and pending commit or push approvals when relevant. Distinguish this working-tree snapshot from changes already committed or subsequently reverted

Mention that unrelated user changes may exist if relevant.

## Context and preferences

Preserve user preferences that affect implementation decisions, especially architectural preferences such as favoring root-cause cleanup over defensive compatibility layers.

Do not include irrelevant personal information.

## Next

State all concrete work that remains, including incomplete requested changes, unresolved failures, pending checks, and user decisions or approvals still needed. Preserve exact paths, symbols, commands, dependencies, and acceptance criteria already established for each next step

If no explicit next task was given, say so and record the most likely continuation only when it was explicitly discussed.

## Pitfalls

Record lessons from previous mistakes or tooling behavior that the next agent must avoid.

Examples include:

- broad autoformatting caused by an editing tool;
- incomplete consumer tracing;
- unnecessary abstraction introduced only to support another unnecessary abstraction.

## Important reasoning preservation

When compressing engineering discussions, preserve conclusions that would otherwise be easy to accidentally reverse later.

For example, if a helper was deleted because:

1. it had two apparent consumers;
2. one consumer turned out to be dead architecture;
3. the remaining single use was simpler inline;

preserve that causal chain with enough detail to understand each finding and why it justified the deletion

Likewise, if a fallback was removed because the underlying API already guarantees the required behavior, preserve that fact.

Do not merely state the final edit when its rationale is important to preventing regression.

## Code snippets

Include code only when one of these is true:

- its exact form is required later;
- it represents an important type/API contract;
- the user explicitly said it must remain unchanged;
- prose would be significantly less precise.

Keep snippets focused, but long enough to preserve the exact contract or implementation detail needed for continuation. Do not truncate required text or replace important branches, parameters, or types with ellipses merely to shorten the handoff

## Size target

Do not compress aggressively or optimize for the smallest possible token count. There is no fixed word target or self-imposed length cap

The handoff must retain the full known engineering state needed to continue safely, especially the detailed changes to each file. Let the amount of distinct relevant information determine the length. A long or complex session should produce a correspondingly long and detailed handoff

Prioritize:

- Preserving every distinct relevant fact, implementation detail, constraint, decision, diagnostic, and unfinished item
- Describing each changed file thoroughly rather than fitting all changes into a small summary budget
- Removing conversational filler without removing the technical substance it surrounds
- Merging only genuine repetition without losing differences in scope, timing, status, or rationale
- Avoiding unnecessary duplication across sections while retaining the details in at least one appropriate section

Short sessions may produce shorter handoffs only when there is genuinely less information to preserve. Never shorten a handoff solely because it already appears long

## Final rule

The compressed context is authoritative handoff state.

Before including any statement, ask:

"Would losing this information make the next coding agent more likely to make a wrong edit, repeat already completed work, violate a user constraint, or misunderstand the repository state?"

If yes or uncertain, preserve it with its relevant context. Omit it only when it is clearly irrelevant or genuinely redundant

Before finishing, cross-check the handoff against the supplied conversation for every changed file, user requirement, decision, validation result, unresolved issue, and pending action. Ensure that none were lost, generalized beyond usefulness, or incorrectly marked complete"""

REFLECT_PROMPT = (
    "TASK: Reflection on the current session. Write everything only in the Agent Notes block "
    "and do NOT change the file structure\n"
    "\n"
    "If there is no AGENTS.md file, create it with this structure:\n"
    "## 1. Project Overview - short description in 1-3 sentences\n"
    "## 2. Stack - every tool in the project, each on a new line\n"
    "## 3. Structure - every file in the project, each on a new line with a one-sentence "
    "description\n"
    "## 4. Code Style - only repeatable rules, skip common knowledge\n"
    "## 5. Constraints - keep empty\n"
    "## 6. Agent Notes - only if you have something to add\n"
    "\n"
    "Analyze all the work done in this session. The full history is already in context, so "
    "re-read it instead of asking\n"
    "\n"
    "Extract ONLY lessons, rules, and project knowledge that will be useful in the future, "
    "for example:\n"
    "- Important architectural decisions and project patterns\n"
    "- Code style and formatting rules\n"
    "- Non-obvious mechanics, pitfalls, and bugs\n"
    "- Dependencies between components\n"
    "- Naming conventions and file structure\n"
    "\n"
    "DO NOT RECORD:\n"
    "- Specific changes that were made because they are in git\n"
    "- Obvious things that are clear from the code\n"
    "- Information already present in AGENTS.md\n"
    "\n"
    "If there is something to add, first read the current AGENTS.md, then append the new "
    "knowledge at the end of the Agent Notes block. Use patch_file for appending instead of "
    "overwriting the whole file\n"
    "\n"
    "WRITING STYLE, NO FLUFF:\n"
    "- Write as compactly as possible. One item is one list element. No intros or preambles\n"
    "- Do not recount how something broke before. Write only the rule, fact, or consequence\n"
    "- Combine related pitfalls into one element instead of several small ones\n"
    "- Drop the obvious: if the rule follows from a function or class name, do not record it\n"
    "- Add code examples only when the rule is incomprehensible without them\n"
    "- List files and APIs by name plus a short purpose, without long descriptions\n"
    "\n"
    "Write the AGENTS.md additions in English because the file is in English. The reflection "
    "message back to the user goes in the user's language"
)
