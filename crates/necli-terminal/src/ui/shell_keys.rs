use super::{
    buffer_editing::default_buffer_key, shell_contracts::ShellBufferHost,
    text_layout::wrapped_cursor_position,
};

pub fn navigate_editor(shell: &mut dyn ShellBufferHost, direction: isize, width: usize) {
    let buf = shell.input_buffer();
    let position =
        wrapped_cursor_position(buf.text(), buf.cursor_position(), width.max(1), direction);
    if let Some(position) = position {
        buf.set_cursor_position(position);
    } else {
        default_buffer_key(shell, if direction < 0 { "up" } else { "down" });
    }
}

pub fn editing_action(action: &str) -> Option<&'static str> {
    Some(match action {
        "delete_word_before" => "a-backspace",
        "left" => "left",
        "right" => "right",
        "home" => "home",
        "end" => "end",
        "word_left" => "c-left",
        "word_right" => "c-right",
        "line_start" => "c-a",
        "line_end" => "c-e",
        "delete_line_before" => "c-w",
        "clear_line_before" => "c-u",
        "delete_line_after" => "c-k",
        "page_up" => "up",
        "page_down" => "down",
        "backspace" => "backspace",
        "delete" => "delete",
        "delete_word_after" => "c-delete",
        _ => return None,
    })
}
