INCOMPLETE_RESPONSE_CONTINUATION = "You have not finished. Continue"
TOKEN_LIMIT_CONTINUATION = (
    "Your previous reply was cut off by the token limit. Continue from where you stopped"
)
STOP_HOOK_CONTINUATION = "The Stop hook blocked completion. Continue the current task"
FINISH_REQUIRED_CONTINUATION = (
    "Continue executing the task or end the turn by calling finish. "
    "If you already gave the answer in your previous response, call finish with no arguments ({}) and do not repeat the answer"
)
REPEAT_TOOL_NOTICE = (
    "[repeat-tool notice]\n"
    "You repeated an identical tool call that already succeeded in the previous round. "
    "Its result is already above. Do not re-issue it"
)


def format_conversation_context(history: list[dict]) -> str:
    """Format restored conversation entries for a model"""
    parts = ["--- CONVERSATION CONTEXT ---"]
    for message in history:
        content = message["content"]
        if len(content) > 2000:
            content = f"{content[:1000]}\n...(truncated)...\n{content[-500:]}"

        parts.append(f"{message['role'].upper()}:\n{content}")

    parts.append("--- END CONTEXT ---")
    return "\n".join(parts)


def append_interrupt_notice(content: str) -> str:
    """Mark an interrupted assistant response"""
    notice = "[Execution stopped by the user]"
    normalized_content = content.strip()
    if notice in normalized_content:
        return normalized_content

    if not normalized_content:
        return notice

    return f"{normalized_content}\n\n{notice}"


def build_stop_hook_continuation(block_reason: str, context_text: str) -> str:
    """Build continuation guidance from a blocking Stop hook"""
    prompt = "\n\n".join(part for part in (block_reason, context_text) if part.strip())
    if not prompt:
        return STOP_HOOK_CONTINUATION

    return prompt


def format_background_results(outputs: list[str]) -> str:
    """Format completed non-shell background results for the next model round"""
    return "[BACKGROUND WORK FINISHED]\n" + "\n---\n".join(outputs)
