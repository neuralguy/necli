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

## Attached files

When the source lists files supplied by the user, preserve each exact path in this separate section. Retain paths from the previous summary as well. Deduplicate identical paths, do not include file contents, and omit this section if there are no attachment paths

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
    "TASK: Improve future agent behavior by maintaining durable, high-value notes in AGENTS.md\n"
    "\n"
    "This is not a session summary or a project documentation task. A successful reflection "
    "may produce no changes\n"
    "\n"
    "REVIEW\n"
    "\n"
    "Read the current AGENTS.md first. Review the available session context: user "
    "corrections, failed approaches, investigations, confirmed findings, and final decisions. "
    "Do not assume missing or compacted history is available\n"
    "\n"
    "Treat existing notes as reference material, not evidence that a new claim is true\n"
    "\n"
    "SELECTION\n"
    "\n"
    "For each candidate note, ask:\n"
    "\n"
    "\"What specific future mistake, wrong decision, or costly rediscovery would this note "
    "prevent?\"\n"
    "\n"
    "Discard the candidate unless you can give a concrete answer grounded in this session\n"
    "\n"
    "Save a note only if ALL of these hold:\n"
    "- Supported: established by inspected code, observed results, an explicit user "
    "instruction, or a confirmed decision. An attempted fix or plausible explanation is not "
    "a confirmed finding\n"
    "- Reusable: applies to a recurring situation beyond the completed task\n"
    "- Actionable: changes a specific future action, decision, check, or search\n"
    "- Non-obvious: not generic engineering advice, not readily apparent from the relevant "
    "code, and not already documented where a future agent would naturally look\n"
    "- Worth retaining: the expected benefit justifies adding permanent context\n"
    "\n"
    "Strong candidates include a verified hidden constraint, a misleading project-specific "
    "convention, the confirmed cause of a costly failed approach, or an explicit user "
    "correction that should govern similar future work. These are examples, not categories "
    "to fill\n"
    "\n"
    "DO NOT SAVE\n"
    "\n"
    "- Work logs, completed changes, commit summaries, test counts, or lists of touched files\n"
    "- Task status, TODOs, temporary workarounds, or one-off environment failures\n"
    "- Speculative causes, unverified fixes, abandoned proposals, or unresolved questions\n"
    "- File/API inventories or descriptions that merely restate names and signatures\n"
    "- Generic advice such as \"read the code first\", \"run tests\", or \"handle edge cases\"\n"
    "- A broad rule inferred from one narrow incident\n"
    "- Information already covered by existing instructions or documentation\n"
    "\n"
    "A code change may reveal a durable constraint. Save the constraint only if it passes "
    "the selection criteria; do not describe the change itself\n"
    "\n"
    "EDITING\n"
    "\n"
    "Modify only the Agent Notes section. Preserve other content and existing headings\n"
    "\n"
    "Compare each surviving candidate with existing notes:\n"
    "- If already covered, skip it\n"
    "- If it materially clarifies an existing note, update that note\n"
    "- If it contradicts an existing note, replace the old claim only when the session "
    "establishes that it is outdated or wrong\n"
    "- Otherwise, append one concise bullet\n"
    "\n"
    "Use patch_file for targeted edits. Do not rewrite the whole file or clean up unrelated "
    "notes\n"
    "\n"
    "If AGENTS.md does not exist, create it only when at least one note qualifies, with "
    "these headings:\n"
    "## 1. Project Overview\n"
    "## 2. Stack\n"
    "## 3. Structure\n"
    "## 4. Code Style\n"
    "## 5. Constraints\n"
    "## 6. Agent Notes\n"
    "\n"
    "If an existing file has no Agent Notes section, add it at the end\n"
    "\n"
    "WRITING\n"
    "\n"
    "Write notes in English\n"
    "- One independent lesson per bullet; merge overlapping lessons\n"
    "- State the relevant scope or trigger, then the fact or required action\n"
    "- Include a short reason only when it helps prevent misapplication\n"
    "- Use exact paths, symbols, or commands only when needed to act on the note\n"
    "- Preserve important conditions and exceptions. Do not turn a local constraint into a "
    "universal rule\n"
    "- No incident narrative, preamble, or repeated justification\n"
    "\n"
    "FINAL CHECK\n"
    "\n"
    "For each proposed addition, finish this sentence internally:\n"
    "\"Without this note, a future agent is likely to ___\"\n"
    "\n"
    "If the answer is vague, speculative, or merely \"know less about the project\", remove "
    "the addition\n"
    "\n"
    "There is no minimum number of notes. Prefer no change over a weak addition\n"
    "\n"
    "Reply briefly in the user's language, stating what knowledge was added or corrected, "
    "or that no durable lessons warranted an update"
)
