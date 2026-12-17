use super::{
    buffer_editing::edit_buffer_key,
    rendering::Renderable,
    shell_contracts::{Buffer, ShellBufferHost},
};
use crossterm::event::Event;
use serde_json::Value;
use std::{cell::RefCell, rc::Rc};
use tokio::sync::oneshot;

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct OverlayProperties {
    pub wants_text: bool,
    pub password: bool,
    pub top_margin_rows: usize,
    pub hint_margin_rows: usize,
    pub expand_height: bool,
    pub restore_input_to_bottom: bool,
    pub show_status: bool,
    pub status_text: Option<String>,
}

#[derive(Default)]
pub struct OverlayState<'a> {
    pub shell: Option<Rc<RefCell<dyn ShellBufferHost + 'a>>>,
    pub future: Option<oneshot::Sender<Value>>,
}

impl OverlayState<'_> {
    pub fn attach_result(&mut self) -> oneshot::Receiver<Value> {
        let (sender, receiver) = oneshot::channel();
        self.future = Some(sender);
        receiver
    }

    pub fn finish(&mut self, result: Value) {
        if let Some(sender) = self.future.take() {
            let _ = sender.send(result);
        }
    }

    pub fn text(&self) -> String {
        self.shell
            .as_ref()
            .map(|s| s.borrow_mut().overlay_buffer().text().to_owned())
            .unwrap_or_default()
    }

    pub fn set_text(&self, value: &str) {
        if let Some(shell) = self.shell.as_ref() {
            let mut shell = shell.borrow_mut();
            let buffer = shell.overlay_buffer();
            let position = buffer.cursor_position();
            *buffer = Buffer::from_text(value);
            buffer.set_cursor_position(position);
        }
    }

    pub fn invalidate(&self) {
        if let Some(shell) = self.shell.as_ref() {
            shell.borrow_mut().invalidate();
        }
    }

    pub fn edit_text_key(&self, key: &str) -> bool {
        self.shell
            .as_ref()
            .is_some_and(|host| edit_buffer_key(host.borrow_mut().overlay_buffer(), key))
    }
}

/// One temporary widget owning the terminal lower region.
pub trait Overlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties::default()
    }
    fn render(&self, width: u16) -> Renderable<'_>;
    fn background_color(&self) -> Option<&str> {
        None
    }
    /// These source menus put key hints on the row immediately after content.
    fn hint_follows_body(&self) -> bool {
        false
    }
    /// Use the whole body rectangle without the inline overlay's trailing gap.
    /// The shell still reserves text input, status and key hints if present.
    fn fills_available_height(&self) -> bool {
        false
    }
    /// A preview has no authority to make decisions on behalf of the next UI.
    fn is_passive_preview(&self) -> bool {
        false
    }
    fn hint(&self) -> &str {
        ""
    }
    fn handle_key(&mut self, _key: &str, _event: Option<&Event>) -> bool {
        false
    }
    fn try_handle_key(&mut self, key: &str, event: Option<&Event>) -> Result<bool, String> {
        Ok(self.handle_key(key, event))
    }
    fn on_text_changed(&mut self, _text: &str) {}
    fn inline_text(&self) -> bool {
        false
    }
    fn set_viewport(&self, _rows: usize, _cursor: usize) {}
    fn replace_catalog(
        &mut self,
        _title: &str,
        _subtitle: String,
        _items: Vec<crate::interfaces::cli::commands::definitions::contracts::MenuItem>,
        _remap: Vec<Option<usize>>,
    ) -> bool {
        false
    }
    fn replace_menu_items(
        &mut self,
        _items: Vec<crate::interfaces::cli::commands::definitions::contracts::MenuItem>,
    ) -> bool {
        false
    }
    fn tick(&mut self, _now: std::time::Instant) -> bool {
        false
    }
    fn take_replacement_text(&mut self) -> Option<String> {
        None
    }
    fn take_reset_text(&mut self) -> bool {
        false
    }
    fn is_finished(&self) -> bool {
        false
    }
    /// This closed catalog has an explicit successor. Keep the previous
    /// alternate screen until the owner mounts it or drops the sender.
    /// Ordinary overlay dismissal does not participate in this handoff.
    fn take_catalog_handoff(&mut self) -> Option<tokio::sync::watch::Receiver<()>> {
        None
    }
    fn version(&self) -> Option<Value> {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn result_is_resolved_once_and_detached_inputs_are_inert() {
        let mut state = OverlayState::default();
        assert_eq!(state.text(), "");
        assert!(!state.edit_text_key("left"));
        state.set_text("ignored");
        let rx = state.attach_result();
        state.finish("first".into());
        state.finish("second".into());
        assert_eq!(rx.await.unwrap(), "first");
    }
}
