from necli.application.sessions.session import Session
from necli.core.models.session import Message


def completed_tasks(*, session: Session, limit: int) -> list[tuple[Message, list[Message], str]]:
    """Return completed prompts, chronological messages and saved answers"""
    tasks = []
    messages: list[Message] = []
    answer = ""
    passed_tool_call = False

    for message in reversed(session.messages):
        if message.role == "tool_call":
            passed_tool_call = True
        elif message.role == "assistant" and not message.intermediate and not answer.strip() and not passed_tool_call and not message.tool_calls:
            answer = message.content
        elif message.role == "user" and not message.synthetic:
            if answer.strip():
                tasks.append((message, list(reversed(messages)), answer))

                if len(tasks) == limit:
                    break

            answer = ""
            passed_tool_call = False
            messages.clear()
            continue

        messages.append(message)

    tasks.reverse()
    return tasks
