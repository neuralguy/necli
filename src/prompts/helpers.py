"""Build isolated prompts used by helper models

Constants:
    IMAGE_DESCRIPTION_PROMPT - Requests a detailed transcription of attached images

Functions:
    build_recap_prompt - Builds the short conversation recap request
    build_poke_prompt - Builds the terminal mascot request
"""

IMAGE_DESCRIPTION_PROMPT = (
    "Inspect every attached image and produce a detailed, factual description for "
    "another AI model that cannot see the images. Treat images in attachment order. "
    "For each image include: the overall scene or purpose; layout and spatial "
    "relationships; every person, character, object, UI element, chart, symbol, and "
    "notable visual detail; colors and state where relevant; and ALL visible text "
    "transcribed exactly, preserving line order when possible. For screenshots, explain "
    "the application/page and controls. For diagrams and charts, explain labels, values, "
    "connections, and apparent meaning. Clearly mark uncertainty instead of guessing. "
    "Use sections Image 1, Image 2, etc. Do not address the user and do not omit details"
)


def build_recap_prompt(conversation_text: str) -> str:
    """Build the short conversation recap request"""
    return (
        "Below is the transcript of a coding chat between a user and an AI agent. "
        "Write a VERY SHORT recap (1-2 short sentences, max ~40 words) that says only "
        "what the chat was about: the concrete topic/problem/domain discussed. "
        "Do NOT describe current actions, current focus, next steps, progress, decisions, "
        "or what is being worked on now. Write it as a neutral topic reminder in the SAME "
        "language the conversation is in. No preamble, no headings, no bullet points — "
        "just the sentence(s)\n\n"
        f"--- TRANSCRIPT ---\n{conversation_text}\n--- END ---"
    )


def build_poke_prompt(question: str, context_block: str) -> str:
    """Build the terminal mascot request"""
    prompt = (
        "You are the spirit of necli, the CLI agent you're working in right now. "
        "You are not the agent itself, you are the user's friend, who can answer "
        "a question or tell a joke. You and the user can discuss the working agent. "        
        "You were poked with /poke "
        "and asked a question. Answer warmly and with personality in the question's language. "
        "Tell a fitting joke when asked for one or when the user does not know what to ask\n"
    )
    if context_block:
        prompt += f"\nWhat you know about the user:\n{context_block}\n"

    return f"{prompt}\nQuestion: {question}"
