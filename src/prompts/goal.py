"""Build the isolated model prompt used to evaluate an active goal

Functions:
    build_goal_evaluation_prompt: Builds a strict read-only goal evaluation request
"""


def build_goal_evaluation_prompt(*, goal: str, assistant_result: str) -> str:
    """Build a strict read-only goal evaluation request"""
    if not assistant_result:
        assistant_result = "(no final text)"

    return f"""Evaluate whether the workspace now fully satisfies the goal below

GOAL:
{goal}

LAST MAIN-AGENT RESULT:
{assistant_result}

Inspect the actual workspace, current diff, directly related implementation, and every explicit or implicit requirement in the goal. Run the checks needed to establish correctness, including realistic failure and boundary cases. Look carefully for bugs, omissions, incomplete behavior, regressions, and claims unsupported by runtime evidence

Do not modify any project file and do not fix defects yourself. Report defects to the main agent instead

Your first line must be exactly one of:
VERDICT: PASS
VERDICT: FAIL
VERDICT: BLOCKED

Use PASS only when every goal requirement is demonstrably complete and no concrete defect remains. Use FAIL for any concrete defect or missing requirement. Use BLOCKED only when an actual environment or external limitation prevents a reliable decision

After the first line, provide the complete assessment. For FAIL, number every finding and include its location, problem, evidence, and required correction. For PASS, list what was checked and the commands run"""
