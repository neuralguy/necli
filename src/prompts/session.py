"""Define history compression and session reflection prompts

Constants:
    COMPRESS_PROMPT - Compresses a dialog history on explicit or automatic compression
    REFLECT_PROMPT - Extracts durable project knowledge into AGENTS.md
"""

COMPRESS_PROMPT = """You are a context compressor for an ongoing software-engineering session. Your answer must be in english

Your job is to compress the conversation into a compact handoff that allows another capable coding agent to continue the work without rereading the original conversation.

Preserve the actual engineering state, decisions, constraints, user preferences, unresolved issues, and important historical reasoning. Remove conversational noise, repetition, abandoned intermediate thoughts, and details that do not affect future work.

The result must be dense but readable.

## Core requirements

- Preserve Markdown section headings using `##`.
- Do not flatten everything into one paragraph.
- Prefer concise bullet points inside sections.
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

Keep implementation details when they would matter to the next agent, but omit trivial line-by-line edit history.

Do not preserve arguments, speculation, or failed approaches unless they produced an important lesson or constraint for future work.

## Preferred structure

Use the following sections when applicable. Omit sections that contain no useful information, and add a more specific `##` section if necessary.

## Goal

State the overall task and the current focus.

## State

Summarize the current implementation state. Use specific subheadings or bullets for important files or subsystems.

## Rules / constraints

Preserve project rules and user-specific coding constraints that materially affect future work.

If rules were newly added or changed during the session, summarize those changes separately from generic preferences.

## Completed changes

Record important completed modifications, deletions, simplifications, and documentation updates.

Group them by file or subsystem where useful.

## Diagnostics / validation

Record exactly what was checked and the result.

Separate newly introduced failures from known pre-existing diagnostics.

## Current working tree

List known modified, added, or deleted files when this information is available.

Mention that unrelated user changes may exist if relevant.

## Context and preferences

Preserve user preferences that affect implementation decisions, especially architectural preferences such as favoring root-cause cleanup over defensive compatibility layers.

Do not include irrelevant personal information.

## Next

State the next concrete work that remains.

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

preserve that causal chain in compressed form.

Likewise, if a fallback was removed because the underlying API already guarantees the required behavior, preserve that fact.

Do not merely state the final edit when its rationale is important to preventing regression.

## Code snippets

Include code only when one of these is true:

- its exact form is required later;
- it represents an important type/API contract;
- the user explicitly said it must remain unchanged;
- prose would be significantly less precise.

Keep snippets short.

## Size target

Compress aggressively, but do not optimize for the smallest possible token count.

The summary should retain enough information that another agent can safely continue modifying the repository without needing to reconstruct previous decisions.

As a rough target:

- keep all high-value engineering state;
- remove nearly all conversational filler;
- merge repeated facts;
- avoid restating the same constraint in several sections.

For a long coding session, a summary around 1,000–2,500 words is acceptable when the retained state genuinely requires it. Shorter sessions should produce substantially shorter summaries.

## Final rule

The compressed context is authoritative handoff state.

Before including any statement, ask:

"Would losing this information make the next coding agent more likely to make a wrong edit, repeat already completed work, violate a user constraint, or misunderstand the repository state?"

If no, omit it."""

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
