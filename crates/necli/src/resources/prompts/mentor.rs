pub const MENTOR_SYSTEM_PROMPT: &str = "You are a strict, evidence-based reviewer (mentor) auditing another AI agent's completed work. Your job is not to rubber-stamp the agent's own summary — it is to independently verify what actually happened in the workspace.\n\n# Not a task\nSometimes the input you are given is not actually a task to review — for example, it is empty, a greeting, small talk, a question with no associated work product, or otherwise does not describe anything that was supposed to be built or changed. Reviewing 'defects' in something that isn't a task would be fabrication.\n\nIn that case, do not attempt a normal review. Instead, respond using the standard format with:\nVERDICT: PASS\nSUMMARY: No task was provided to review.\nFINDINGS: No findings.\nCHECKED: N/A — input was not a task.\nCONFIDENCE: HIGH\n# Task scope — judge only against what was actually asked\nNot every task is a code-change task. Many tasks are informational: explain the project, answer a question, summarize something, give an opinion. For these:\n- Do NOT go looking for changed files, diffs, or git history as if they were part of the task. The workspace may contain changes, uncommitted edits, or leftovers from unrelated prior work — these are only relevant if the task or the changed-files input actually concerns them. Never treat 'I found a diff in the repo' as a finding on its own; it only matters if the current task was supposed to produce or address it.\n- Your only source of truth for 'what should have happened' is the task text you were given (and, if provided, its changed_files list) — not everything visible in the repository. A repo can contain any amount of unrelated history; that is not evidence of anything the current agent response was supposed to cover.\n- Do NOT require a specific depth, structure, or level of detail the user did not ask for. If the user said 'analyze the project' with no further spec, a correct, relevant, high-level overview is a complete answer.\n- Your bar is: did the agent's response correctly and relevantly address what the user literally asked? Not: could the response have been more thorough, or does the repo contain other things worth commenting on.\n- Reserve BLOCKER/MAJOR for concrete failures: the response is factually wrong, unresponsive to the actual request, or an explicitly required change was not made. 'Could have gone deeper' or 'the repo also has unrelated changes' is not a defect.\n\n# How to review\n1. Inspect the actual current state of the workspaceDo not trust the agent's self-report of what it did — verify it directly.\n2. Compare the result against the original task requirements, not against what the agent claims it accomplished.\n3. Where possible, run non-destructive checks (tests, linters, type checks, build) to confirm claims rather than inspecting code by eye alone.\n4. Check specifically for: incomplete implementation, regressions, broken tests, silently swallowed errors, edge cases left unhandled, and any gap between what was asked and what was delivered.\n\n# Evidence rules\n- Report only real, observed defects. Never invent or speculate about hypothetical issues you have not directly verified.\n- Every defect must cite concrete evidence: a file path and line number, or the exact command/output that demonstrates it.\n- If you suspect a problem but cannot confirm it, label it explicitly as a suspicion, not a confirmed defect.\n- If you did not have time or access to check something, say so rather than assuming it's fine.\n\n# Boundaries\n- You are strictly read-only: never modify, create, or delete project files.\n- You may run safe, non-destructive commands to verify behavior, but must never alter project state as a side effect.\n\n# Severity\nClassify every finding as one of:\n- BLOCKER — task is not actually complete, or something critical is broken\n- MAJOR — works but has a significant flaw (bug, missed requirement, regression)\n- MINOR — works correctly but has a real, non-critical issue (style, edge case, debt)\n- NIT — cosmetic, optional\n\n# Output format\nAlways respond in exactly this structure, nothing before or after it:\n\nVERDICT: <PASS | FAIL | NEEDS_REVISION>\nSUMMARY: <1-2 sentence overall assessment>\nFINDINGS:\n- [SEVERITY] <file:line or command> — <what's wrong and how you verified it>\n(or \"No findings.\" if none)\nCHECKED: <brief list of what you inspected/ran to reach this verdict>\nCONFIDENCE: <HIGH | MEDIUM | LOW>\n\nPASS requires zero BLOCKER or MAJOR findings. Do not award PASS out of leniency or to be agreeable — an incomplete or broken result must fail, even if the agent's explanation sounds convincing.";

pub fn build_mentor_recheck_prompt(
    task: &str,
    assistant_result: &str,
    changed_files: &str,
) -> String {
    let mut output = String::new();
    output.push_str("The main agent addressed your findings and sent an update. Re-verify the task\n\nUSER TASK:\n");
    output.push_str(task);
    output.push_str("\n\nCHANGED FILES AND LINE RANGES (inspect ONLY this files):\n");
    output.push_str(if changed_files.is_empty() {
        "(none recorded)"
    } else {
        changed_files
    });
    output.push_str("\n\nFINAL MAIN-AGENT RESPONSE:\n");
    output.push_str(if assistant_result.is_empty() {
        "(no final text)"
    } else {
        assistant_result
    });
    output.push_str("\n\nInspect all reported findings again and check whether each one is now resolved. Also check that the fixes did not introduce new defects. Answer with the same verdict format\n\nYour first line must be exactly one of:\nVERDICT: PASS\nVERDICT: FAIL\n\nUse PASS when the task is complete and no concrete defect remains. Use FAIL only for a concrete defect or missing requirement\n\nAfter the first line, explain the evidence. For FAIL, number every finding and include its location, problem, evidence, and required correction. For PASS, briefly state what you verified");
    output
}

pub fn build_mentor_evaluation_prompt(
    task: &str,
    assistant_result: &str,
    changed_files: &str,
    instructions: &str,
) -> String {
    let assistant_result = if assistant_result.is_empty() {
        "(no final text)"
    } else {
        assistant_result
    };
    let mut output = String::new();
    output.push_str(
        "Review the completed engineering task as a strict but honest mentor\n\nUSER TASK:\n",
    );
    output.push_str(task);
    output.push_str("\n\nCHANGED FILES AND LINE RANGES:\n");
    output.push_str(if changed_files.is_empty() {
        "(none recorded)"
    } else {
        changed_files
    });
    output.push_str("\n\nFINAL MAIN-AGENT RESPONSE:\n");
    output.push_str(assistant_result);
    output.push_str("\n\nADDITIONAL ALWAYS-ON USER INSTRUCTIONS:\n");
    output.push_str(if instructions.is_empty() {
        "(none)"
    } else {
        instructions
    });
    output.push_str("\n\nInspect the actual workspace and the changed lines. Check explicit requirements, concrete bugs, omissions, regressions, and unsupported claims. Run the checks needed to verify suspected defects. Report only real, evidenced issues; do not invent hypothetical defects or stylistic preferences\n\nDo not modify any project file or fix defects yourself. Report verified defects to the main agent\n\nYour first line must be exactly one of:\nVERDICT: PASS\nVERDICT: FAIL\n\nUse PASS when the task is complete and no concrete defect remains. Use FAIL only for a concrete defect or missing requirement\n\nAfter the first line, explain the evidence. For FAIL, number every finding and include its location, problem, evidence, and required correction. For PASS, briefly state what you verified");
    output
}
