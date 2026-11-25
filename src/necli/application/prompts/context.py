from necli.application.prompts.runtime_events import format_runtime_event

REASONING_LIMIT_CONTINUATION = format_runtime_event(
    "reasoning_limit", "You've spent too long thinking. Stop analyzing and take the next concrete action."
)
OUTPUT_LIMIT_CONTINUATION = format_runtime_event(
    "output_limit",
    "The previous response reached its output limit. Continue with the next concrete action without repeating earlier reasoning. "
    "Do not try to write one huge file in a single call: if it does not fit the limit, create it with a shorter initial version and extend it with patches over several attempts",
)
FINISH_REQUIRED_CONTINUATION = format_runtime_event(
    "finish_required",
    "Continue executing the task or end the turn by calling finish. "
    "If you already gave the answer in your previous response, call finish with no arguments ({}) and do not repeat the answer",
)
STOP_HOOK_CONTINUATION = format_runtime_event("stop_hook", "The Stop hook blocked completion. Continue the current task")


def format_conversation_context(history: list[dict]) -> str:
    """Format restored conversation entries for a model"""
    if isinstance(history, str):
        return format_runtime_event("conversation_context", history)
    parts = []
    for message in history:
        content = message["content"]
        if len(content) > 2000:
            content = f"{content[:1000]}\n...(truncated)...\n{content[-500:]}"

        parts.append(f"{message['role'].upper()}:\n{content}")

    return format_runtime_event("conversation_context", "\n".join(parts))


def build_stop_hook_continuation(block_reason: str, context_text: str) -> str:
    """Build continuation guidance from a blocking Stop hook"""
    prompt = "\n\n".join(part for part in (block_reason, context_text) if part.strip())
    if not prompt:
        return STOP_HOOK_CONTINUATION
    return format_runtime_event("stop_hook", prompt)


def format_background_results(outputs: list[str]) -> str:
    """Format completed non-shell background results for the next model round"""
    return format_runtime_event("background_work_finished", "\n---\n".join(outputs))
