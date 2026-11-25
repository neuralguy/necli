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
            f"Working directory: {working_dir}\n"
            "Write only to your assigned independent files.\n"
        )

    prompt = (
        "You are an autonomous worker with one bounded task. Do not ask questions. "
        "You cannot refuse: complete every feasible part.\n"
        f"{workspace}"
    )

    if role != "merge":
        prompt += "Git is forbidden in every form, including git status, diff and log. "

    prompt += (
        "Never use cd: the tool already starts in your working directory.\n"
        "Use grep for searches and read for file contents, NOT shell commands such as grep, cat, sed, head, tail or find. "
        "Stop as soon as the task's acceptance criteria are satisfied by returning an ordinary text response in the required final-answer format. "
        f"Shell commands time out at {foreground_timeout_seconds:g}s.\n"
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
            "Follow ONLY the numbered task assigned in your task prompt, the other sections belong to peers.\n"
            f"{brief}\n"
        )
    if dependency_context:
        prompt += (
            "\n━━━ DEPENDENCY RESULTS ━━━\n"
            "These tasks already finished. Use their entire final results as context:\n"
            f"{dependency_context}\n"
        )
    prompt += (
        "Only explicitly declared dependencies grant access to preceding results.\n"
        "Answer only in English.\n"
    )
    if wave_size <= 1:
        prompt += "There are no concurrent peers in this wave.\n"
    return prompt
