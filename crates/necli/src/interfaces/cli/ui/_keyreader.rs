use crossterm::{
    event::{self, Event, KeyEvent, KeyEventKind},
    terminal,
};
use std::{
    io,
    time::{Duration, Instant},
};

pub struct RawMode {
    restore: bool,
}
impl RawMode {
    pub fn enter() -> io::Result<Self> {
        let restore = !terminal::is_raw_mode_enabled()?;
        if restore {
            terminal::enable_raw_mode()?;
        }
        Ok(Self { restore })
    }
}
impl Drop for RawMode {
    fn drop(&mut self) {
        if self.restore {
            let _ = terminal::disable_raw_mode();
        }
    }
}
pub fn drain_keys() -> io::Result<()> {
    while event::poll(Duration::ZERO)? {
        let _ = event::read()?;
    }
    Ok(())
}
pub fn wait_for_key(timeout: Option<Duration>) -> io::Result<Option<KeyEvent>> {
    let deadline = timeout.map(|duration| Instant::now() + duration);
    loop {
        if let Some(deadline) = deadline {
            if !event::poll(deadline.saturating_duration_since(Instant::now()))? {
                return Ok(None);
            }
        }
        if let Event::Key(event) = event::read()? {
            if event.kind != KeyEventKind::Release {
                return Ok(Some(event));
            }
        }
    }
}

/// Preserve text-entry characters separately from menu accelerators.
pub fn _normalize_text(ch: char) -> String {
    match ch {
        '\r' | '\n' => "enter".into(),
        '\x03' | '\x04' => "ctrl-c".into(),
        '\x10' => "ctrl-p".into(),
        '\x7f' | '\x08' => "backspace".into(),
        _ => ch.to_string(),
    }
}
pub fn _normalize(ch: char) -> String {
    match ch {
        'q' | 'Q' | '\x03' | '\x04' => "ctrl-c".into(),
        'j' => "down".into(),
        'k' => "up".into(),
        '\r' | '\n' => "enter".into(),
        '\x10' => "ctrl-p".into(),
        _ => ch.to_string(),
    }
}
/// Alternate raw Windows console input. Crossterm provides decoded events
/// on a native terminal, while buffered legacy consoles provide these pairs.
pub fn _read_key_impl(chars: &mut std::str::Chars<'_>, text_input: bool) -> Option<String> {
    let ch = chars.next()?;
    let key = match ch {
        '\0' | '\u{e0}' => match chars.next()? {
            'H' => "up",
            'P' => "down",
            'M' => "right",
            'K' => "left",
            'G' => "home",
            'O' => "end",
            'I' => "page-up",
            'Q' => "page-down",
            _ => "",
        },
        '\x1b' => match chars.next() {
            Some('[' | 'O') => match chars.next()? {
                'A' => "up",
                'B' => "down",
                'C' => "right",
                'D' => "left",
                'H' => "home",
                'F' => "end",
                _ => "",
            },
            _ => "escape",
        },
        _ => {
            return Some(if text_input {
                _normalize_text(ch)
            } else {
                _normalize(ch)
            })
        }
    };
    Some(key.to_string())
}
pub fn drain_buffered_keys(chars: &mut std::str::Chars<'_>, text_input: bool) -> Option<String> {
    let mut last = None;
    while let Some(key) = _read_key_impl(chars, text_input) {
        if matches!(key.as_str(), "enter" | "ctrl-c" | "escape") {
            return Some(key);
        }
        last = Some(key);
    }
    last
}
pub fn menu_event(key: &str) -> Option<KeyEvent> {
    use crossterm::event::{KeyCode as K, KeyModifiers as M};
    let code = match key {
        "up" => K::Up,
        "down" => K::Down,
        "left" => K::Left,
        "right" => K::Right,
        "home" => K::Home,
        "end" => K::End,
        "page-up" => K::PageUp,
        "page-down" => K::PageDown,
        "escape" => K::Esc,
        "enter" => K::Enter,
        "ctrl-c" => return Some(KeyEvent::new(K::Char('c'), M::CONTROL)),
        "ctrl-p" => return Some(KeyEvent::new(K::Char('p'), M::CONTROL)),
        s if s.chars().count() == 1 => K::Char(s.chars().next()?),
        _ => return None,
    };
    Some(KeyEvent::new(code, M::NONE))
}
