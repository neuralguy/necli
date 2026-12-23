//! Shared framing for the JSON event streams consumed by provider adapters.
//! HTTP chunk boundaries, UTF-8 character boundaries, and SSE lines are
//! independent. A trailing fragment without a line terminator is not evidence
//! of completion.
use super::_retry::ProviderError;
use serde_json::Value;

#[derive(Debug, PartialEq)]
pub(super) enum Event {
    Data { value: Value, is_error: bool },
    Done,
}

/// Unknown error payloads must not be logged, retried with the same request,
/// or treated as a successful response when a later [DONE] arrives.
pub(super) fn invalid_error() -> ProviderError {
    ProviderError::permanent("Provider returned an invalid SSE error event")
}

// Do not carry the full HTTP error (including headers and causes) in
// every successful frame. Convert only on the way out of the decoder.
#[derive(Debug)]
pub(super) enum FrameError {
    MalformedErrorEvent,
    Utf8(std::str::Utf8Error),
    Json(serde_json::Error),
}

impl From<FrameError> for ProviderError {
    fn from(error: FrameError) -> Self {
        match error {
            FrameError::MalformedErrorEvent => invalid_error(),
            FrameError::Utf8(error) => Self::from(error.to_string()),
            FrameError::Json(error) => Self::from(error),
        }
    }
}

type FrameResult<T> = Result<T, FrameError>;
pub(super) type ParseJson = fn(&str) -> serde_json::Result<Value>;

pub(super) struct Decoder {
    line: Vec<u8>,
    after_cr: bool,
    at_start: bool,
    frame: Frame,
}

impl Decoder {
    pub(super) fn new(parse: ParseJson) -> Self {
        Self {
            line: Vec::new(),
            after_cr: false,
            at_start: true,
            frame: Frame {
                parse,
                is_error: false,
                multiline: String::new(),
            },
        }
    }

    pub(super) fn feed<'a>(
        &'a mut self,
        bytes: &'a [u8],
    ) -> impl Iterator<Item = FrameResult<Event>> + 'a {
        bytes
            .split_inclusive(|b| matches!(b, b'\r' | b'\n'))
            .filter_map(|part| self.push(part).transpose())
    }

    pub(super) fn finish(self) -> FrameResult<()> {
        if self.frame.is_error {
            return Err(FrameError::MalformedErrorEvent);
        }
        Ok(())
    }

    fn push(&mut self, part: &[u8]) -> FrameResult<Option<Event>> {
        // Treat CRLF as one delimiter even when a read ends exactly on CR.
        if std::mem::take(&mut self.after_cr) && part == b"\n" {
            return Ok(None);
        }
        let Some((&delimiter @ (b'\r' | b'\n'), text)) = part.split_last() else {
            self.line.extend_from_slice(part);
            return Ok(None);
        };
        self.after_cr = delimiter == b'\r';
        let bytes = if self.line.is_empty() {
            text
        } else {
            self.line.extend_from_slice(text);
            self.line.as_slice()
        };
        let mut line = std::str::from_utf8(bytes).map_err(|error| {
            if self.frame.is_error {
                FrameError::MalformedErrorEvent
            } else {
                FrameError::Utf8(error)
            }
        })?;
        if std::mem::take(&mut self.at_start) {
            line = line.strip_prefix('\u{feff}').unwrap_or(line);
        }
        let result = self.frame.accept(line.trim());
        self.line.clear();
        result
    }
}

struct Frame {
    parse: ParseJson,
    is_error: bool,
    multiline: String,
}

impl Frame {
    fn accept(&mut self, line: &str) -> FrameResult<Option<Event>> {
        if line.is_empty() {
            let is_error = std::mem::take(&mut self.is_error);
            if self.multiline.is_empty() {
                return if is_error {
                    Err(FrameError::MalformedErrorEvent)
                } else {
                    Ok(None)
                };
            }
            let parsed = (self.parse)(&self.multiline);
            self.multiline.clear();
            return Self::event(parsed, is_error);
        }
        if let Some(name) = line.strip_prefix("event:") {
            self.is_error = name.trim().eq_ignore_ascii_case("error");
            return Ok(None);
        }
        let Some(data) = line.strip_prefix("data:").map(str::trim) else {
            return Ok(None);
        };
        if !self.multiline.is_empty() {
            self.multiline.push('\n');
            self.multiline.push_str(data);
            return Ok(None);
        }
        if data == "[DONE]" {
            return if self.is_error {
                Err(FrameError::MalformedErrorEvent)
            } else {
                Ok(Some(Event::Done))
            };
        }
        // Some compatible servers omit blank separators. Dispatch complete
        // JSON lines eagerly, but parse a split object just once more at the
        // frame boundary instead of re-parsing each increasingly long prefix.
        let parsed = (self.parse)(data);
        if parsed.as_ref().is_err_and(serde_json::Error::is_eof) {
            self.multiline.push_str(data);
            return Ok(None);
        }
        Self::event(parsed, std::mem::take(&mut self.is_error))
    }

    fn event(parsed: serde_json::Result<Value>, is_error: bool) -> FrameResult<Option<Event>> {
        match parsed {
            Ok(value @ Value::Object(_)) => Ok(Some(Event::Data { value, is_error })),
            _ if is_error => Err(FrameError::MalformedErrorEvent),
            Err(error) if error.is_data() => Err(FrameError::Json(error)),
            _ => Ok(None),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn every_byte_split_preserves_bom_multibyte_text_and_crlf_state() {
        let wire = concat!(
            "\u{feff}event: Error\r\n",
            "data: {\r\n: comment\r\ndata: \"message\":\"Привет 🌎\"}\r\n\r\n",
            "data: {\"id\":1}\r\rdata: [DONE]\n\n"
        )
        .as_bytes();
        for split in 0..=wire.len() {
            let mut parser = Decoder::new(|s| serde_json::from_str(s));
            let (left, right) = wire.split_at(split);
            let mut events = Vec::new();
            for bytes in [left, right] {
                events.extend(parser.feed(bytes).collect::<FrameResult<Vec<_>>>().unwrap());
            }
            assert_eq!(
                events,
                [
                    Event::Data {
                        value: json!({"message":"Привет 🌎"}),
                        is_error: true
                    },
                    Event::Data {
                        value: json!({"id":1}),
                        is_error: false
                    },
                    Event::Done,
                ],
                "split at byte {split}"
            );
        }
    }

    #[test]
    fn accepts_line_delimited_json_without_accepting_unterminated_done() {
        let mut decoder = Decoder::new(|s| serde_json::from_str(s));
        let wire = b"data: {\"id\":1}\ndata: {\"id\":2}\ndata: [DONE]";
        let events = decoder.feed(wire).collect::<FrameResult<Vec<_>>>().unwrap();
        assert_eq!(
            events,
            [
                Event::Data {
                    value: json!({"id":1}),
                    is_error: false
                },
                Event::Data {
                    value: json!({"id":2}),
                    is_error: false
                },
            ]
        );
        assert!(matches!(decoder.feed(b"\n").next(), Some(Ok(Event::Done))));
    }

    #[test]
    fn incomplete_error_at_eof_is_not_a_clean_end() {
        let mut decoder = Decoder::new(|s| serde_json::from_str(s));
        assert!(decoder.feed(b"event: error\ndata: {\n").next().is_none());
        assert_eq!(
            decoder.finish().map_err(ProviderError::from),
            Err(invalid_error())
        );
    }

    #[test]
    fn non_json_heartbeats_do_not_abort_a_valid_stream() {
        let mut decoder = Decoder::new(|s| serde_json::from_str(s));
        let wire = b"event: ping\ndata: ping\n\ndata: [DONE]\n\n";
        let events = decoder.feed(wire).collect::<FrameResult<Vec<_>>>().unwrap();
        assert_eq!(events, [Event::Done]);
        decoder.finish().unwrap();
    }

    #[test]
    fn invalid_utf8_is_an_error_not_an_invisible_delta() {
        let mut decoder = Decoder::new(|s| serde_json::from_str(s));
        assert!(decoder.feed(b"data: \xff\n").next().unwrap().is_err());
    }
}
