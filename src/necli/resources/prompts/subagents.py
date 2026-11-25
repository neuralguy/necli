"""Task-bounded subagent instructions, independent of the parent conversation."""


def build_subagent_system_extension(
    working_dir: str,
    branch: str | None,
    preset_name: str,
    preset_body: str,
    dependency_context: str,
    wave_size: int,
    progress_path: str,
    scratchpad_path: str,
    scratchpad_content: str,
    foreground_timeout_seconds: float,
    role: str | None = None,
    brief: str = "",
    goal_items: tuple[tuple[str, str], ...] = (),
    output_headings: tuple[str, ...] | None = None,
) -> str:
    """Build the worker-specific prompt while the old orchestration API is migrated."""
    if branch:
        workspace = (
            f"Working directory: {working_dir} (isolated worktree: {branch}). "
            "The orchestrator owns workspace allocation and integration validation.\n"
        )
    else:
        workspace = (
            f"Working directory: {working_dir} (shared). "
            "Write only to your assigned independent files.\n"
        )

    prompt = (
        "\n\n━━━ SUBAGENT ━━━\n"
        "You are an autonomous worker with one bounded task. Do not ask the user questions. "
        "You cannot refuse or return BLOCKED: complete every feasible part and report "
        "unresolved facts within the required answer sections.\n"
        f"{workspace}"
        + ("Merge role only: Git is permitted exclusively in your assigned integration worktree "
         "for merge/status/diff/add/commit and read-only inspection. "
         if role == "merge" else
         "Git is forbidden in every form, including git status, diff and log. ")
        + "Never use cd: the tool already starts in your working directory.\n"
        + "Use grep for searches and read for file contents, not shell commands such as "
        "grep, cat, sed, head, tail or find. Modify files with native patch_file/create_file, "
        "never shell redirection. Do not write comments or refactor unrelated code.\n"
        "Read only useful ranges, reuse dependency findings, and batch independent tool calls. "
        "Stop as soon as the task's acceptance criteria are satisfied. "
        f"Shell has no background mode here and foreground commands time out at {foreground_timeout_seconds:g}s.\n"
    )
    if role == "scout":
        prompt += (
            "\nROLE: SCOUT. Read-only reconnaissance. Find all and only directly related files "
            "and concrete line ranges, plus their import relationships. Give the implementer "
            "enough context to act without repeating your investigation.\n"
            "Final answer with standalone headings (no alternate status headings):\n"
            "FINDINGS\npath - lines N-M: one sentence describing relevance\n"
            "IMPORTS\npath - imported module/file names\n"
        )
    elif role in ("implementer", "implement"):
        prompt += (
            "\nROLE: IMPLEMENT. Implement the assigned behavior and its regression tests. "
            "Use scout findings, inspecting additional callers/contracts only when necessary. "
            "Run targeted checks, correct failures, then stop.\n"
            "Final answer with standalone headings:\n"
            "IMPLEMENTATION\nUp to five sentences describing the result.\n"
            "CHANGED\npath - one sentence explaining the actual change\n"
            "VERIFICATION\ncommand/check - actual outcome\n"
        )
    elif role in ("verifier", "verify"):
        prompt += (
            "\nROLE: VERIFY. Independently inspect actual results and changed ranges, "
            "run relevant checks, and compare only against supplied acceptance criteria. "
            "Never modify project files. Do not repeat the bug investigation. "
            "Mark an unverified criterion as failed, not passed. "
            "A failed criterion needs specific output or path:line evidence. "
            "Do not invent defects or extra criteria.\n"
            "Final answer with standalone headings:\n"
            "CHECKED\ncheck - result\n"
            "GOAL\n[task.criterion] supplied criterion - ✅ or ❌\n"
            "OUTSTANDING\ncriterion - now: ...; expected: ...; evidence: ...\n"
            "Write none in OUTSTANDING if no issues remain.\n"
        )
    elif role == "merge":
        prompt += (
            "\nROLE: MERGE. Merge ALL listed predecessor branches into your assigned "
            "integration worktree with git merge --no-ff --no-edit <branch>. "
            "Resolve conflicts with read/patch_file, then git add -- <paths> and git commit --no-edit. "
            "Use only ordinary commits, never --amend or --autostash. "
            "Run each Git command separately without shell operators or expansion. "
            "Never modify the user's working branch; never push/reset/checkout/branch/rebase. "
            "Finish with a clean worktree and all listed commits reachable from HEAD. "
            "No output format required.\n"
        )
    else:
        prompt += "\nComplete only the assigned task and give a factual, concise final response.\n"

    if preset_body:
        prompt += f"\n━━━ AGENT PRESET: {preset_name} ━━━\n{preset_body}\n"
    if output_headings is not None:
        prompt += ("\nCUSTOM ROLE OUTPUT CONTRACT: Use these standalone headings in order: "
                   + ", ".join(output_headings) + ". "
                   "For verify, CHECKED, GOAL and OUTSTANDING are always mandatory.\n")
    if role == "verify" and goal_items:
        prompt += ("\n━━━ ACCEPTANCE CRITERIA ━━━\n"
                   "Check each requirement and report exactly these IDs in GOAL:\n"
                   + "".join(f"[{key}] {criterion}\n" for key, criterion in goal_items))
    if brief:
        prompt += (
            "\n━━━ PHASE BRIEF ━━━\n"
            "Follow ONLY the numbered task assigned in your task prompt; "
            "the other sections belong to peers.\n"
            f"{brief}\n"
        )
    if dependency_context:
        prompt += (
            "\n━━━ DEPENDENCY RESULTS ━━━\n"
            "These tasks already finished. Use their entire final results as context:\n"
            f"{dependency_context}\n"
        )
    prompt += (
        "\nDo not poll or sleep while waiting for peer agents. "
        "Only explicitly declared dependencies grant access to preceding results.\n"
        "Answer in the task language. Section headings remain in English.\n"
    )
    if wave_size <= 1:
        prompt += "There are no concurrent peers in this wave.\n"
    return prompt
