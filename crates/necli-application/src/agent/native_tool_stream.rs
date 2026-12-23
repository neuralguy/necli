use crate::core::{
    json_parser::loads_lenient,
    model_mapper::{json_dumps, value_text, truthy},
    models::primitives::JsonMap,
    ports::diagnostics::DiagnosticSink,
};
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::sync::Arc;

pub fn merge_argument_fragment(current: &str, piece: &str) -> String {
    if piece.is_empty() {
        current.into()
    } else if piece.starts_with(current) {
        piece.into()
    } else {
        format!("{current}{piece}")
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum CallState {
    #[default]
    Collecting,
    Sealed,
    Executed,
}
impl CallState {
    pub const COLLECTING: Self = Self::Collecting;
    pub const SEALED: Self = Self::Sealed;
    pub const EXECUTED: Self = Self::Executed;
    pub fn name(self) -> &'static str {
        match self {
            Self::Collecting => "COLLECTING",
            Self::Sealed => "SEALED",
            Self::Executed => "EXECUTED",
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct NativeCall {
    pub index: i64,
    pub id: String,
    pub name: String,
    pub arguments: String,
    pub state: CallState,
    json_started: bool,
    json_complete: bool,
    json_invalid: bool,
    json_in_string: bool,
    json_escape: bool,
    json_stack: Vec<char>,
    text_position: usize,
    text_started: bool,
    text_complete: bool,
    text_parts: String,
}

impl NativeCall {
    pub fn new(index: i64) -> Self {
        Self {
            index,
            ..Default::default()
        }
    }
    pub fn with_arguments(index: i64, id: &str, name: &str, arguments: &str) -> Self {
        let mut call = Self {
            index,
            id: id.into(),
            name: name.into(),
            ..Default::default()
        };
        call.append_argument_fragment(arguments);
        call
    }

    fn _scan_json_fragment(&mut self, fragment: &str) {
        if fragment.is_empty() || self.json_invalid {
            return;
        }
        for ch in fragment.chars() {
            if self.json_complete {
                if !ch.is_whitespace() {
                    self.json_invalid = true;
                }
                continue;
            }
            if !self.json_started {
                if ch.is_whitespace() {
                    continue;
                }
                if ch != '{' {
                    self.json_invalid = true;
                    return;
                }
                self.json_started = true;
                self.json_stack.push('}');
                continue;
            }
            if self.json_in_string {
                if self.json_escape {
                    self.json_escape = false;
                } else if ch == '\\' {
                    self.json_escape = true;
                } else if ch == '"' {
                    self.json_in_string = false;
                }
                continue;
            }
            match ch {
                '"' => self.json_in_string = true,
                '{' => self.json_stack.push('}'),
                '[' => self.json_stack.push(']'),
                '}' | ']' => {
                    if self.json_stack.last() != Some(&ch) {
                        self.json_invalid = true;
                        return;
                    }
                    self.json_stack.pop();
                    if self.json_stack.is_empty() {
                        self.json_complete = true;
                    }
                }
                _ => (),
            }
        }
    }

    pub fn append_argument_fragment(&mut self, piece: &str) {
        if piece.is_empty() || piece == self.arguments {
            return;
        }
        let suffix = piece.strip_prefix(self.arguments.as_str()).unwrap_or(piece);
        self.arguments.push_str(suffix);
        self._scan_json_fragment(suffix);
    }

    /// Decode a leading text field without requiring a closing quote. Positions are UTF-8 bytes.
    pub fn preview_text(&mut self) -> String {
        if self.text_complete {
            return self.text_parts.clone();
        }
        if !self.text_started {
            let Some(after_brace) = self.arguments.trim_start().strip_prefix('{') else {
                return String::new();
            };
            let key = after_brace.trim_start();
            let mut decoder = serde_json::Deserializer::from_str(key).into_iter::<String>();
            if !matches!(decoder.next(), Some(Ok(ref s)) if s == "text") {
                return String::new();
            }
            let Some(text) = key[decoder.byte_offset()..]
                .trim_start()
                .strip_prefix(':')
                .and_then(|s| s.trim_start().strip_prefix('"'))
            else {
                return String::new();
            };
            self.text_position = self.arguments.len() - text.len();
            self.text_started = true;
        }
        while self.text_position < self.arguments.len() {
            let remain = &self.arguments[self.text_position..];
            let ch = remain.chars().next().unwrap();
            if ch == '"' {
                self.text_complete = true;
                break;
            }
            if ch == '\\' {
                let mut end = if remain.starts_with("\\u") { 6 } else { 2 };
                let Some(escape) = remain.get(..end) else {
                    break;
                };
                if end == 6
                    && u16::from_str_radix(&escape[2..], 16)
                        .is_ok_and(|c| (0xD800..=0xDBFF).contains(&c))
                {
                    end += 6;
                }
                let Some(escape) = remain.get(..end) else {
                    break;
                };
                let Ok(decoded) = serde_json::from_str::<String>(&format!("\"{escape}\"")) else {
                    break;
                };
                self.text_parts.push_str(&decoded);
                self.text_position += end;
            } else {
                if ch < ' ' {
                    break;
                }
                self.text_parts.push(ch);
                self.text_position += ch.len_utf8();
            }
        }
        self.text_parts.clone()
    }

    pub fn is_valid_json(&self) -> bool {
        !self.arguments.is_empty()
            && self.json_complete
            && !self.json_invalid
            && !self.json_in_string
            && self.json_stack.is_empty()
            && self.parsed_args().is_some()
    }

    pub fn parsed_args(&self) -> Option<JsonMap> {
        match loads_lenient(&self.arguments).ok()? {
            Value::Object(args) => Some(args),
            _ => None,
        }
    }
}

#[derive(Default)]
pub struct NativeToolStreamParser {
    pub diagnostics: Option<Arc<dyn DiagnosticSink>>,
    calls: IndexMap<i64, NativeCall>,
    sealed: HashSet<i64>,
    finished: bool,
    pub late_chunks: i64,
}

impl NativeToolStreamParser {
    pub fn new(diagnostics: Option<Arc<dyn DiagnosticSink>>) -> Self {
        Self {
            diagnostics,
            ..Default::default()
        }
    }
    pub fn calls(&self) -> Vec<&NativeCall> {
        self.calls.values().collect()
    }
    pub fn calls_mut(&mut self) -> impl Iterator<Item = &mut NativeCall> {
        self.calls.values_mut()
    }
    pub fn call_mut(&mut self, index: i64) -> Option<&mut NativeCall> {
        self.calls.get_mut(&index)
    }

    pub fn feed(&mut self, chunks: &[JsonMap]) -> Vec<NativeCall> {
        let mut ready = vec![];
        if self.finished {
            return ready;
        }
        for chunk in chunks {
            let index = chunk
                .get("index")
                .and_then(|v| v.as_i64().or_else(|| v.as_bool().map(i64::from)))
                .unwrap_or(0);
            if self.sealed.contains(&index) {
                self.late_chunks += 1;
                if let Some(sink) = &self.diagnostics {
                    sink.record(
                        "DEBUG",
                        "stream.chunk.late",
                        "Ignored sealed-call chunk",
                        json!({"index":index, "late_chunks":self.late_chunks})
                            .as_object()
                            .unwrap(),
                    );
                }
                continue;
            }
            if self.calls.last().is_some_and(|(&last, _)| index > last) {
                for (&previous_index, call) in &mut self.calls {
                    if previous_index < index
                        && !self.sealed.contains(&previous_index)
                        && call.is_valid_json()
                    {
                        call.state = CallState::Sealed;
                        self.sealed.insert(previous_index);
                        ready.push(call.clone());
                    }
                }
            }
            let call = self
                .calls
                .entry(index)
                .or_insert_with(|| NativeCall::new(index));
            if let Some(name) = chunk
                .get("name")
                .filter(|v| truthy(v) && call.name.is_empty())
            {
                call.name = value_text(name);
            }
            if let Some(id) = chunk.get("id").filter(|v| truthy(v) && call.id.is_empty()) {
                call.id = value_text(id);
            }
            match chunk.get("args") {
                Some(Value::String(s)) => call.append_argument_fragment(s),
                Some(value @ Value::Object(_)) => {
                    call.append_argument_fragment(&json_dumps(value, false))
                }
                _ => (),
            }
            if call.state == CallState::Collecting
                && !call.name.is_empty()
                && call.is_valid_json()
                && !self.sealed.contains(&index)
            {
                call.state = CallState::Sealed;
                self.sealed.insert(index);
                ready.push(call.clone());
            }
        }
        ready
    }

    pub fn finish(&mut self) -> Vec<NativeCall> {
        self.finished = true;
        let mut ready = vec![];
        for (&index, call) in &mut self.calls {
            if self.sealed.insert(index) {
                call.state = CallState::Sealed;
                ready.push(call.clone());
            }
        }
        if self.late_chunks != 0 {
            if let Some(sink) = &self.diagnostics {
                sink.record(
                    "INFO",
                    "stream.chunk.late.summary",
                    "Native stream finished with late chunks",
                    json!({"late_chunks":self.late_chunks}).as_object().unwrap(),
                );
            }
        }
        ready
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preview_recovers_utf16_pairs_across_fragments_and_incremental_escapes() {
        let mut call = NativeCall::with_arguments(0, "", "finish", r#" { "text" : "привет\uD83E"#);
        assert_eq!(call.preview_text(), "привет");
        call.append_argument_fragment(r#"\uDD80!\nline"#);
        assert_eq!(call.preview_text(), "привет🦀!\nline");
        call.append_argument_fragment(r#"","more":[{}]}"#);
        assert!(call.is_valid_json());
        assert_eq!(call.preview_text(), "привет🦀!\nline");
        call.append_argument_fragment("garbage");
        assert!(!call.is_valid_json());
    }
}
