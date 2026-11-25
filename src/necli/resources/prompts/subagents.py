from importlib.resources import files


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
    role: str = "implement",
    brief: str = "",
    goal_items: tuple[tuple[str, str], ...] = (),
) -> str:
    """Combine a bundled role prompt with the worker's runtime context"""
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
        "Stop as soon as the task's acceptance criteria are satisfied by calling finish with text containing the required final answer. Ordinary text does not complete a worker task. "
        f"Shell has no background mode here and foreground commands time out at {foreground_timeout_seconds:g}s.\n"
    )

    prompt += "\n" + files(package="necli.resources.bundle").joinpath("agents", role, "AGENT.md").read_text(encoding="utf-8")

    if preset_body:
        prompt += f"\n━━━ AGENT PRESET: {preset_name} ━━━\n{preset_body}\n"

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
