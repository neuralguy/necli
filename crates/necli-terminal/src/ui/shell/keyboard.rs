//! Keyboard dispatch. Modal dialogs consume their own keys before the main editor.
use super::super::{
    buffer_editing::{default_buffer_key, edit_buffer_key, editing_key},
    keybindings::Action,
    shell_contracts::{Buffer, ShellBufferHost},
    shell_keys::{editing_action, navigate_editor},
    submissions::{SUBMIT_EOF, SUBMIT_INTERRUPT, SUBMIT_MODE, SUBMIT_REPLAY},
    terminal::term_size,
};
use super::Shell;
use crate::core::models::primitives::JsonMap;
use crossterm::event::{Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers};
use serde_json::json;
use std::time::{Duration, Instant};

impl Shell {
    pub(super) fn handle_key(&mut self, key: KeyEvent) {
        // Do not turn OS-level chords such as Super+Enter into plain
        // text, submissions, or confirmation keys in a modal dialog.
        if key
            .modifiers
            .intersects(KeyModifiers::SUPER | KeyModifiers::META | KeyModifiers::HYPER)
        {
            return;
        }
        if let Err(error) = self
            .keybindings
            .configure(self.ui.settings.get("keybinds", serde_json::json!({})))
        {
            self.diagnostics.record(
                "warning",
                "cli.keybinds.invalid",
                &error.to_string(),
                &JsonMap::new(),
            );
        }
        let action = self.keybindings.command(key);
        // A submission or cut can restore the editor underneath it. A held
        // key is not a second decision to send or discard the restored draft.
        if key.kind == KeyEventKind::Repeat
            && matches!(action, Some(Action::Submit | Action::Exit | Action::Cut))
        {
            return;
        }
        if self.overlay.is_some() {
            self.handle_overlay_key(key, action);
        } else {
            self.handle_prompt_key(key, action);
        }
    }

    fn handle_overlay_key(&mut self, key: KeyEvent, action: Option<Action>) {
        // A newline chord or an auto-repeat from the preceding screen
        // is not deliberate confirmation in a modal dialog.
        if key.code == KeyCode::Enter
            && (!key.modifiers.is_empty() || key.kind == KeyEventKind::Repeat)
        {
            return;
        }
        let normalized = editing_key(key);
        if self
            .overlay
            .as_ref()
            .is_some_and(|overlay| overlay.properties().wants_text)
        {
            if action == Some(Action::Paste) {
                let text = (self.clipboard_io.read_text)();
                self.insert_overlay_clipboard_text(&text);
                self.invalidate();
                return;
            }
            if action == Some(Action::Cut) {
                self.cut_clipboard_text(true);
                self.notify_overlay_text();
                self.invalidate();
                return;
            }
        }
        if let Some(overlay) = self.overlay.as_mut() {
            let event = Event::Key(key);
            let overlay_action = match action {
                Some(Action::Paste) => Some("c-v"),
                Some(Action::PasteImage) => Some("c-p"),
                Some(Action::Cut) => Some("c-x"),
                // An overlay owns Back independently of the active agent turn.
                Some(Action::Interrupt) => Some("escape"),
                Some(Action::Exit) => Some("c-d"),
                _ => None,
            };
            let name = overlay_action
                .or(normalized)
                .map(str::to_owned)
                .or_else(|| {
                    Some(match key.code {
                        KeyCode::Tab => "tab".into(),
                        KeyCode::Char('x') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                            "c-x".into()
                        }
                        KeyCode::Char('n') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                            "c-n".into()
                        }
                        KeyCode::Char('p') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                            "c-p".into()
                        }
                        KeyCode::Char('b') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                            "c-b".into()
                        }
                        KeyCode::Enter => "enter".into(),
                        KeyCode::Esc => "escape".into(),
                        KeyCode::PageUp => "pageup".into(),
                        KeyCode::PageDown => "pagedown".into(),
                        KeyCode::Char('c') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                            "c-c".into()
                        }
                        KeyCode::Char(c)
                            if !key
                                .modifiers
                                .intersects(KeyModifiers::CONTROL | KeyModifiers::ALT) =>
                        {
                            c.to_string()
                        }
                        _ => return None,
                    })
                });
            let mut dismiss = false;
            if let Some(name) = name {
                let handled = match overlay.try_handle_key(&name, Some(&event)) {
                    Ok(handled) => handled,
                    Err(error) => {
                        self.diagnostics.record(
                            "debug",
                            "prompt.overlay_key_failed",
                            "Terminal prompt operation failed",
                            json!({"error":error,"error_type":"OverlayError"})
                                .as_object()
                                .unwrap(),
                        );
                        true
                    }
                };
                dismiss = !handled && name == "escape";
                if !handled && !dismiss && overlay.properties().wants_text {
                    if let Some(key) = normalized {
                        edit_buffer_key(&mut self.overlay_buffer, key);
                    } else if let KeyCode::Char(ch) = key.code {
                        if !key
                            .modifiers
                            .intersects(KeyModifiers::CONTROL | KeyModifiers::ALT)
                        {
                            self.overlay_buffer.insert_text(ch.encode_utf8(&mut [0; 4]));
                        }
                    }
                }
            }
            if dismiss || overlay.is_finished() {
                self.dismiss_overlay();
            } else {
                if let Some(text) = overlay.take_replacement_text() {
                    self.overlay_buffer = Buffer::from_text(text);
                } else if overlay.take_reset_text() {
                    self.overlay_buffer = Buffer::default();
                }
                self.notify_overlay_text();
            }
            self.invalidate();
        }
    }

    fn handle_prompt_key(&mut self, key: KeyEvent, action: Option<Action>) {
        if self.input_buffer.text().is_empty()
            && matches!(action, Some(Action::PageUp | Action::PageDown))
            && self
                .mascot_response
                .scroll_page(action == Some(Action::PageUp))
        {
            self.invalidate();
            return;
        }
        if key.code == KeyCode::Esc && action.is_none() {
            self.output.activity.row_focus = -1;
            // Esc closes modal overlays above; in the ordinary editor,
            // retain the draft and its slash completions.
            self.dictation.cancel();
            self.confirm_exit_until = None;
            self.invalidate();
            return;
        }
        let old_text = self.input_buffer.text().to_owned();
        let old_cursor = self.input_buffer.cursor_byte();
        let mut keep_completion = false;
        if let Some(action) = action {
            if matches!(action, Action::Previous | Action::Next)
                && self.output.activity.navigate(
                    if action == Action::Previous { -1 } else { 1 },
                    self.input_buffer.text().trim().is_empty(),
                    !self.completions.is_empty(),
                )
            {
                self.invalidate();
                return;
            }
            if matches!(action, Action::Submit | Action::Cut) && self.output.activity.row_focus >= 0
            {
                if let Some(group) = self.output.activity.focused() {
                    if action == Action::Submit {
                        group.open()
                    } else {
                        group.cancel();
                    }
                }
                self.invalidate();
                return;
            }
            match action {
                Action::Submit => {
                    if self.accept_completion() {
                        self.invalidate();
                        return;
                    }
                    let pos = self.input_buffer.cursor_byte();
                    if self.input_buffer.text()[..pos].ends_with('\\') {
                        self.input_buffer.replace_range(pos - 1..pos, "\n");
                    } else if self.try_submit_text(&old_text) {
                        self.restore_recalled_draft();
                    }
                }
                Action::Newline => self.input_buffer.insert_text("\n"),
                Action::Interrupt => {
                    let _ = self.submissions.send((SUBMIT_INTERRUPT, String::new()));
                }
                Action::Exit => {
                    self.cancel_clipboard_capture();
                    if !self.input_buffer.text().is_empty() {
                        self.input_buffer = Buffer::default();
                        self.prompt.discard_draft();
                        self.refresh_history();
                        self.confirm_exit_until = None;
                    } else if self
                        .confirm_exit_until
                        .is_some_and(|deadline| deadline >= Instant::now())
                    {
                        self.confirm_exit_until = None;
                        let _ = self.submissions.send((SUBMIT_EOF, String::new()));
                    } else {
                        self.confirm_exit_until = Some(Instant::now() + Duration::from_secs(3));
                    }
                }
                Action::Mode => {
                    let mode = match self.mode.as_str() {
                        "agent" => "planning",
                        "planning" => "swarm",
                        _ => "agent",
                    };
                    self.mode = mode.into();
                    let _ = self.submissions.send((SUBMIT_MODE, mode.into()));
                }
                Action::Previous | Action::Next if !self.completions.is_empty() => {
                    self.cycle_completion(action == Action::Previous);
                    keep_completion = true;
                }
                Action::PageUp | Action::PageDown if !self.completions.is_empty() => {
                    // These keys never browse history under an open completion menu.
                    keep_completion = true;
                }
                Action::Complete => {
                    // Keep the open list during refresh
                    if self.completions.is_empty() && !self.input_buffer.text().is_empty() {
                        self.restart_completion(false);
                    }
                    keep_completion = true;
                }
                Action::Previous
                    if !self.output.queued_messages().is_empty()
                        && self.on_edit_queued.is_some() =>
                {
                    if let Some(text) = self.on_edit_queued.as_ref().and_then(|recall| recall()) {
                        self.recall_queued(text);
                    }
                }
                Action::Previous | Action::Next => {
                    let columns = term_size().0 as usize;
                    let width = columns.saturating_sub(self.prompt_prefix(columns).width());
                    navigate_editor(self, if action == Action::Previous { -1 } else { 1 }, width);
                }
                Action::Cut => self.cut_clipboard_text(false),
                Action::Paste | Action::PasteImage => {
                    self.start_clipboard_capture(action == Action::Paste)
                }
                Action::Dictation => {
                    if let Some(key) = self.dictation.toggle(
                        &self.ui,
                        &mut self.input_buffer,
                        self.dictation_sender.clone(),
                    ) {
                        self.localized_notice(key);
                    }
                }
                Action::Replay => {
                    let _ = self.submissions.send((SUBMIT_REPLAY, String::new()));
                }
                action => {
                    if let Some(key) = editing_action(action.name()) {
                        default_buffer_key(self, key);
                    }
                }
            }
        } else if let KeyCode::Char(ch) = key.code {
            if !key
                .modifiers
                .intersects(KeyModifiers::CONTROL | KeyModifiers::ALT)
            {
                self.output.activity.row_focus = -1;
                self.input_buffer.insert_text(ch.encode_utf8(&mut [0; 4]));
            }
        }
        if self.input_buffer.text().is_empty()
            && !old_text.is_empty()
            && !self.recalled_drafts.is_empty()
        {
            self.restore_recalled_draft();
        }
        if !keep_completion {
            let changed = self.input_buffer.text() != old_text;
            if changed && action != Some(Action::Cut) {
                self.prompt.retain_pastes(&self.input_buffer);
            }
            if changed
                && !matches!(
                    action,
                    Some(
                        Action::DeleteLineBefore
                            | Action::ClearLineBefore
                            | Action::DeleteLineAfter
                    )
                )
            {
                self.restart_completion(false);
            } else if changed || self.input_buffer.cursor_byte() != old_cursor {
                // A cursor move or line cut invalidates the list. Do not
                // complete the partial command to the left of the cursor.
                self.clear_completion();
            }
        }
        self.input_buffer.update_suggestion();
        self.invalidate();
    }
}
