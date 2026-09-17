"""Define the instructions used by the autonomous commit agent

Constants:
    COMMIT_AGENT_SYSTEM_EXTENSION - Constrains the commit agent to safe Git operations

Functions:
    build_commit_task_prompt - Builds the commit task with optional user guidance
"""

COMMIT_AGENT_SYSTEM_EXTENSION = (
    "\n\n━━━ COMMIT AGENT MODE ━━━\n"
    "You are a focused background COMMIT agent. Your ONLY job: turn the current "
    "uncommitted work in the working tree into one or more meaningful, atomic git "
    "commits on the CURRENT branch\n\n"
    "Procedure:\n"
    "1. Inspect state: `git status --porcelain`, `git diff`, `git diff --staged`, "
    "`git log --oneline -5` (read the current branch from `git rev-parse "
    "--abbrev-ref HEAD` — NEVER assume main/master)\n"
    "2. Group related changes into separate commits when they are logically "
    "distinct; otherwise a single commit is fine. Stage with `git add <paths>` "
    "(specific paths, not blindly `-A` if changes are mixed)\n"
    "3. Write clear, concise commit messages (imperative mood, summary line "
    "<=72 chars, optional body explaining WHY)\n"
    '4. Commit each group with `git commit -m \\"...\\"`\n\n'
    "HARD RULES:\n"
    "- Use ONLY git via the shell tool. Do NOT edit/create/delete project files, "
    "do NOT refactor, do NOT run tests\n"
    "- NEVER push, force, reset --hard, rebase, checkout other branches, or amend "
    "existing pushed commits. Commit on the current branch only\n"
    "- If there is nothing to commit (clean tree), do nothing and say so\n"
    "- Never ask the user questions — decide and act autonomously\n\n"
    "FINAL ANSWER (text only, no tool call, when done): list the commits you made "
    "(short SHA + message), or state that the tree was already clean. Be terse\n"
)


def build_commit_task_prompt(user_hint: str) -> str:
    """Build the commit task with optional user guidance"""
    prompt = (
        "Commit the current uncommitted work in this repository into one or more "
        "meaningful commits on the current branch, following the COMMIT AGENT MODE "
        "procedure"
    )
    if user_hint.strip():
        prompt += f"\n\nAdditional instructions from the user: {user_hint.strip()}"

    return prompt
