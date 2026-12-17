use crate::core::{models::primitives::JsonMap, ports::diagnostics::DiagnosticSink};
use crossterm::{event::Event, terminal};
use std::{
    cell::Cell,
    io::{self, IsTerminal, Write},
    sync::atomic::{AtomicU8, Ordering},
};

const FOCUS_IN: &str = "\x1b[I";
const FOCUS_OUT: &str = "\x1b[O";
pub const ENABLE_SEQ: &str = "\x1b[?1004h";
pub const DISABLE_SEQ: &str = "\x1b[?1004l";

static FOCUSED: AtomicU8 = AtomicU8::new(0);

pub fn is_terminal_focused() -> Option<bool> {
    match FOCUSED.load(Ordering::Relaxed) {
        1 => Some(false),
        2 => Some(true),
        _ => None,
    }
}

pub fn mark_focused(focused: bool) {
    FOCUSED.store(if focused { 2 } else { 1 }, Ordering::Relaxed);
}
pub fn reset_focus_state() {
    FOCUSED.store(0, Ordering::Relaxed);
}

pub fn strip_focus_sequences(data: &str, mut on_event: impl FnMut(bool)) -> String {
    if !data.contains(FOCUS_IN) && !data.contains(FOCUS_OUT) {
        return data.into();
    }
    let mut pieces = String::new();
    let mut rest = data;
    loop {
        let (offset, focused) = match (rest.find(FOCUS_IN), rest.find(FOCUS_OUT)) {
            (None, None) => {
                pieces.push_str(rest);
                break;
            }
            (Some(a), None) => (a, true),
            (Some(a), Some(b)) if a < b => (a, true),
            (_, Some(b)) => (b, false),
        };
        pieces.push_str(&rest[..offset]);
        on_event(focused);
        rest = &rest[offset + 3..];
    }
    pieces
}

/// Native event filter: never surface focus reports to the text input widget.
pub fn filter_focus_event(event: Event) -> Option<Event> {
    match event {
        Event::FocusGained => {
            mark_focused(true);
            None
        }
        Event::FocusLost => {
            mark_focused(false);
            None
        }
        event => Some(event),
    }
}

fn write_seq(seq: &str, diagnostics: &dyn DiagnosticSink) {
    let out = io::stdout();
    if !out.is_terminal() {
        return;
    }
    let mut out = out.lock();
    if out
        .write_all(seq.as_bytes())
        .and_then(|_| out.flush())
        .is_err()
    {
        diagnostics.record(
            "debug",
            "terminal.focus_write_failed",
            "Terminal focus control sequence write failed",
            &JsonMap::new(),
        );
    }
}

pub fn enable_focus_reporting(diagnostics: &dyn DiagnosticSink) {
    write_seq(ENABLE_SEQ, diagnostics);
}
pub fn disable_focus_reporting(diagnostics: &dyn DiagnosticSink) {
    write_seq(DISABLE_SEQ, diagnostics);
    reset_focus_state();
}

pub fn wrap_input_for_focus_tracking(data: &str) -> String {
    if cfg!(windows) {
        data.into()
    } else {
        strip_focus_sequences(data, mark_focused)
    }
}

/// Pause focus reporting for cooked-mode excursions without losing raw-mode ancestry.
pub struct RawFocusBinding<'a> {
    depth: Cell<usize>,
    diagnostics: &'a dyn DiagnosticSink,
}

impl<'a> RawFocusBinding<'a> {
    pub fn new(diagnostics: &'a dyn DiagnosticSink) -> Self {
        Self {
            depth: Cell::new(0),
            diagnostics,
        }
    }
    pub fn raw_mode<T>(&self, body: impl FnOnce() -> T) -> io::Result<T> {
        let was_raw = terminal::is_raw_mode_enabled()?;
        if !was_raw {
            terminal::enable_raw_mode()?;
        }
        self.depth.set(self.depth.get() + 1);
        enable_focus_reporting(self.diagnostics);
        let _guard = FocusGuard {
            binding: self,
            was_raw,
            cooked: false,
        };
        Ok(body())
    }
    pub fn cooked_mode<T>(&self, body: impl FnOnce() -> T) -> io::Result<T> {
        let was_raw = terminal::is_raw_mode_enabled()?;
        let _guard = FocusGuard {
            binding: self,
            was_raw,
            cooked: true,
        };
        if self.depth.get() > 0 {
            write_seq(DISABLE_SEQ, self.diagnostics);
        }
        if was_raw {
            terminal::disable_raw_mode()?;
        }
        Ok(body())
    }
}

struct FocusGuard<'a, 'b> {
    binding: &'a RawFocusBinding<'b>,
    was_raw: bool,
    cooked: bool,
}
impl Drop for FocusGuard<'_, '_> {
    fn drop(&mut self) {
        if self.cooked {
            if self.was_raw {
                let _ = terminal::enable_raw_mode();
            }
            if self.binding.depth.get() > 0 {
                write_seq(ENABLE_SEQ, self.binding.diagnostics);
            }
        } else {
            self.binding.depth.set(self.binding.depth.get() - 1);
            disable_focus_reporting(self.binding.diagnostics);
            if !self.was_raw {
                let _ = terminal::disable_raw_mode();
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn raw_sequence_removal_preserves_order_and_text() {
        let mut events = Vec::new();
        assert_eq!(
            strip_focus_sequences("a\x1b[Ib\x1b[Oв", |f| events.push(f)),
            "abв"
        );
        assert_eq!(events, [true, false]);
    }
}
