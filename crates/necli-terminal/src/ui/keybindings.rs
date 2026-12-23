use crossterm::event::{KeyCode, KeyEvent, KeyEventKind, KeyModifiers};
use indexmap::IndexMap;
use serde_json::Value;
use std::{collections::HashMap, fmt};

// Wire names remain stable for settings, localization and public callers;
// live dispatch uses typed actions and a reverse key index.
macro_rules! shortcuts {
    ($($action:ident: $name:literal = $default:literal),+ $(,)?) => {
        #[derive(Clone, Copy, Debug, PartialEq, Eq)]
        pub(super) enum Action { $($action),+ }

        impl Action {
            pub(super) const fn name(self) -> &'static str {
                match self { $(Self::$action => $name),+ }
            }
        }

        const ACTIONS: &[(Action, &str)] = &[$((Action::$action, $default)),+];
        pub const DEFAULT_KEYBINDS: &[(&str, &str)] = &[$(($name, $default)),+];
    };
}

shortcuts! {
    Submit: "submit" = "enter",
    Newline: "newline" = "alt+enter",
    Previous: "previous" = "up",
    Next: "next" = "down",
    Interrupt: "interrupt" = "ctrl+c",
    Exit: "exit" = "ctrl+d",
    Mode: "mode" = "tab",
    Complete: "complete" = "ctrl+space",
    Replay: "replay" = "ctrl+o",
    Cut: "cut" = "ctrl+x",
    Paste: "paste" = "ctrl+v",
    PasteImage: "paste_image" = "ctrl+p",
    Dictation: "dictation" = "ctrl+t",
    DeleteWordBefore: "delete_word_before" = "alt+backspace",
    Left: "left" = "left",
    Right: "right" = "right",
    Home: "home" = "home",
    End: "end" = "end",
    WordLeft: "word_left" = "ctrl+left",
    WordRight: "word_right" = "ctrl+right",
    LineStart: "line_start" = "ctrl+a",
    LineEnd: "line_end" = "ctrl+e",
    DeleteLineBefore: "delete_line_before" = "ctrl+w",
    ClearLineBefore: "clear_line_before" = "ctrl+u",
    DeleteLineAfter: "delete_line_after" = "ctrl+k",
    PageUp: "page_up" = "pageup",
    PageDown: "page_down" = "pagedown",
    Backspace: "backspace" = "backspace",
    Delete: "delete" = "delete",
    DeleteWordAfter: "delete_word_after" = "ctrl+delete",
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct KeybindError {
    pub reason: &'static str,
    pub action: String,
}
impl fmt::Display for KeybindError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}", self.reason, self.action)
    }
}
impl std::error::Error for KeybindError {}
fn error(reason: &'static str, action: impl Into<String>) -> KeybindError {
    KeybindError {
        reason,
        action: action.into(),
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Keybind {
    pub code: KeyCode,
    pub modifiers: KeyModifiers,
}
impl Keybind {
    pub fn from_event(event: KeyEvent) -> Self {
        canonical(event.code, event.modifiers)
    }
}
fn canonical(mut code: KeyCode, mut modifiers: KeyModifiers) -> Keybind {
    if code == KeyCode::BackTab {
        code = KeyCode::Tab;
        modifiers |= KeyModifiers::SHIFT;
    }
    if code == KeyCode::Null {
        code = KeyCode::Char(' ');
        modifiers |= KeyModifiers::CONTROL;
    }
    if let KeyCode::Char(ch) = code {
        if modifiers.intersects(KeyModifiers::CONTROL | KeyModifiers::ALT) {
            code = KeyCode::Char(ch.to_ascii_lowercase());
        }
        if modifiers.contains(KeyModifiers::CONTROL) && !modifiers.contains(KeyModifiers::SHIFT) {
            let equivalent = match ch.to_ascii_lowercase() {
                'i' => Some(KeyCode::Tab),
                'm' => Some(KeyCode::Enter),
                'h' => Some(KeyCode::Backspace),
                '@' => Some(KeyCode::Char(' ')),
                _ => None,
            };
            if let Some(key) = equivalent {
                code = key;
                if ch != '@' {
                    modifiers.remove(KeyModifiers::CONTROL);
                }
            }
        }
    }
    Keybind { code, modifiers }
}

pub fn parse_keybind(value: &str) -> Result<Option<Keybind>, KeybindError> {
    let normalized = value
        .trim()
        .to_lowercase()
        .replace("ctrl+", "c-")
        .replace("ctrl-", "c-")
        .replace("alt+", "a-")
        .replace("alt-", "a-")
        .replace("shift+", "s-")
        .replace("shift-", "s-")
        .replace('+', "-");
    if normalized.is_empty() || normalized == "off" {
        return Ok(None);
    }
    let (alt, key) = normalized
        .strip_prefix("a-")
        .map_or((KeyModifiers::empty(), normalized.as_str()), |key| {
            (KeyModifiers::ALT, key)
        });
    // The source accepts prompt-toolkit's VT key vocabulary, not all
    // combinations representable by Crossterm. For example Ctrl+Enter
    // must show a validation error instead of saving an unusable shortcut.
    let key = match key {
        "backspace" => "c-h",
        "c-space" => "c-@",
        "enter" => "c-m",
        "tab" => "c-i",
        "s-c-left" => "c-s-left",
        "s-c-right" => "c-s-right",
        "s-c-home" => "c-s-home",
        "s-c-end" => "c-s-end",
        _ => key,
    };
    let (mods, base) = if let Some(base) = key.strip_prefix("c-s-") {
        (KeyModifiers::CONTROL | KeyModifiers::SHIFT, base)
    } else if let Some(base) = key.strip_prefix("c-") {
        (KeyModifiers::CONTROL, base)
    } else if let Some(base) = key.strip_prefix("s-") {
        (KeyModifiers::SHIFT, base)
    } else {
        (KeyModifiers::empty(), key)
    };
    let code = match base {
        "escape" if mods == KeyModifiers::SHIFT => KeyCode::Esc,
        "tab" if mods == KeyModifiers::SHIFT => KeyCode::Tab,
        "delete" => KeyCode::Delete,
        "insert" => KeyCode::Insert,
        "up" => KeyCode::Up,
        "down" => KeyCode::Down,
        "left" => KeyCode::Left,
        "right" => KeyCode::Right,
        "home" => KeyCode::Home,
        "end" => KeyCode::End,
        "pageup" => KeyCode::PageUp,
        "pagedown" => KeyCode::PageDown,
        _ if base.starts_with('f')
            && base.len() > 1
            && (mods.is_empty() || mods == KeyModifiers::CONTROL) =>
        {
            let number = base[1..]
                .parse::<u8>()
                .ok()
                .filter(|n| (1..=24).contains(n) && base[1..] == n.to_string())
                .ok_or_else(|| error("invalid", ""))?;
            KeyCode::F(number)
        }
        _ => {
            let mut chars = base.chars();
            let ch = chars.next().ok_or_else(|| error("invalid", ""))?;
            let allowed = if mods == KeyModifiers::CONTROL {
                ch.is_ascii_alphanumeric() || matches!(ch, '@' | '\\' | ']' | '^' | '_')
            } else if mods == (KeyModifiers::CONTROL | KeyModifiers::SHIFT) {
                ch.is_ascii_digit()
            } else if mods.is_empty() && alt == KeyModifiers::ALT {
                use unicode_general_category::{get_general_category, GeneralCategory as Category};
                !matches!(
                    get_general_category(ch),
                    Category::Control
                        | Category::Format
                        | Category::PrivateUse
                        | Category::Unassigned
                        | Category::Surrogate
                        | Category::LineSeparator
                        | Category::ParagraphSeparator
                        | Category::SpaceSeparator
                )
            } else {
                false
            };
            if chars.next().is_some() || !allowed {
                return Err(error("invalid", ""));
            }
            KeyCode::Char(ch)
        }
    };
    Ok(Some(canonical(code, mods | alt)))
}

#[derive(Default)]
struct Resolved {
    names: IndexMap<&'static str, Option<Keybind>>,
    actions: HashMap<Keybind, Action>,
}

pub fn resolve_keybinds(
    overrides: &Value,
) -> Result<IndexMap<&'static str, Option<Keybind>>, KeybindError> {
    Ok(resolve(overrides)?.names)
}

fn resolve(overrides: &Value) -> Result<Resolved, KeybindError> {
    let overrides = overrides.as_object().ok_or_else(|| error("invalid", ""))?;
    for (action, value) in overrides {
        if !DEFAULT_KEYBINDS.iter().any(|(name, _)| *name == action) {
            return Err(error("unknown", action.clone()));
        }
        if !value.is_string() {
            return Err(error("invalid", action.clone()));
        }
    }
    let mut resolved = Resolved::default();
    for &(command, default) in ACTIONS {
        let action = command.name();
        let keys = parse_keybind(
            overrides
                .get(action)
                .and_then(Value::as_str)
                .unwrap_or(default),
        )?;
        if keys.is_none() && command == Action::Submit {
            return Err(error("submit_required", ""));
        }
        if let Some(key) = keys {
            if let Some(other) = resolved.actions.insert(key, command) {
                let other = other.name();
                let other = if overrides.contains_key(other) && !overrides.contains_key(action) {
                    action
                } else {
                    other
                };
                return Err(error("conflict", other));
            }
        }
        resolved.names.insert(action, keys);
    }
    Ok(resolved)
}
pub struct KeyboardBindings {
    keys: HashMap<Keybind, Action>,
    overrides: Value,
}
impl Default for KeyboardBindings {
    fn default() -> Self {
        let overrides = serde_json::json!({});
        Self {
            keys: resolve(&overrides)
                .expect("built-in shortcuts do not conflict")
                .actions,
            overrides,
        }
    }
}
impl KeyboardBindings {
    pub fn configure(&mut self, overrides: Value) -> Result<(), KeybindError> {
        if self.overrides != overrides {
            self.keys = resolve(&overrides)?.actions;
            self.overrides = overrides;
        }
        Ok(())
    }
    pub fn action(&self, event: KeyEvent) -> Option<&'static str> {
        self.command(event).map(Action::name)
    }

    pub(super) fn command(&self, event: KeyEvent) -> Option<Action> {
        if event.kind == KeyEventKind::Release {
            return None;
        }
        self.keys.get(&Keybind::from_event(event)).copied()
    }
}
