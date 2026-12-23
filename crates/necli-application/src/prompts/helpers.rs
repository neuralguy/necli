pub const IMAGE_DESCRIPTION_PROMPT: &str = concat!(
    "Inspect every attached image and produce a detailed, factual description for ",
    "another AI model that cannot see the images. Treat images in attachment order. ",
    "For each image include: the overall scene or purpose; layout and spatial ",
    "relationships; every person, character, object, UI element, chart, symbol, and ",
    "notable visual detail; colors and state where relevant; and ALL visible text ",
    "transcribed exactly, preserving line order when possible. For screenshots, explain ",
    "the application/page and controls. For diagrams and charts, explain labels, values, ",
    "connections, and apparent meaning. Clearly mark uncertainty instead of guessing. ",
    "Use sections Image 1, Image 2, etc. Do not address the user and do not omit details"
);

pub fn build_recap_prompt(conversation_text: &str) -> String {
    format!(
        concat!(
            "Below is the transcript of a coding chat between a user and an AI agent. ",
            "Write a VERY SHORT recap (1-2 short sentences, max ~40 words) that says only ",
            "what the chat was about: the concrete topic/problem/domain discussed. ",
            "Do NOT describe current actions, current focus, next steps, progress, decisions, ",
            "or what is being worked on now. Write it as a neutral topic reminder in the SAME ",
            "language the conversation is in. No preamble, no headings, no bullet points — ",
            "just the sentence(s)\n\n",
            "--- TRANSCRIPT ---\n{}\n--- END ---"
        ),
        conversation_text
    )
}

pub fn build_poke_prompt(question: &str, context_block: &str) -> String {
    let mut prompt = concat!(
        "You are the spirit of necli, the CLI agent you're working in right now. ",
        "You are not the agent itself, you are the user's friend, who can answer ",
        "a question or tell a joke. You and the user can discuss the working agent. ",
        "You were poked with /poke ",
        "and asked a question. Answer warmly and with personality in the question's language. ",
        "Tell a fitting joke when asked for one or when the user does not know what to ask. ",
        "When needed, make up to five tool calls in one batch, then answer using their results\n"
    )
    .to_owned();
    if !context_block.is_empty() {
        prompt.push_str(&format!(
            "\nWhat you know about the user:\n{context_block}\n"
        ));
    }
    format!("{prompt}\nQuestion: {question}")
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserve_prompt_separators() {
        assert!(build_recap_prompt("a\nb").ends_with("--- TRANSCRIPT ---\na\nb\n--- END ---"));
        assert!(build_poke_prompt("q", "ctx")
            .ends_with("results\n\nWhat you know about the user:\nctx\n\nQuestion: q"));
        assert!(build_poke_prompt("q", "").ends_with("results\n\nQuestion: q"));
    }
}
