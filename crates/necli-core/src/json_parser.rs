use regex::{Captures, Regex};
use serde::Deserialize;
use serde_json::{Deserializer, Value};
use std::sync::LazyLock;

// Ordered alternatives are significant: a doubled backslash must not start
// another escape, and a complete Unicode sequence precedes a bare marker.
static INVALID_ESCAPE_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"\\\\|\\u[0-9a-fA-F]{4}|\\["\\/bfnrt]|\\([^"\\/bfnrtu])|\\u"#).unwrap()
});

fn strip_invalid_escape<'a>(token: &Captures<'a>) -> &'a str {
    if let Some(invalid) = token.get(1) {
        return invalid.as_str();
    }
    let original = token.get(0).unwrap().as_str();
    if original == r"\u" {
        "u"
    } else {
        original
    }
}

pub fn fix_invalid_json_escapes(json_str: &str) -> String {
    INVALID_ESCAPE_RE
        .replace_all(json_str, |token: &Captures<'_>| {
            strip_invalid_escape(token).to_owned()
        })
        .into_owned()
}

const MAX_INTEGER_DIGITS: usize = 4300;

/// Recognize Unicode decimal (Nd) digits. Adjacent sets, such as the five
/// mathematical sets, are each ten digits wide.
fn decimal_digit(c: char) -> Option<char> {
    use unicode_general_category::{get_general_category, GeneralCategory::DecimalNumber};

    if c.is_ascii_digit() {
        return Some(c);
    }
    if get_general_category(c) != DecimalNumber {
        return None;
    }
    let code = c as u32;
    let mut first = code;
    while first > 0
        && char::from_u32(first - 1)
            .is_some_and(|earlier| get_general_category(earlier) == DecimalNumber)
    {
        first -= 1;
    }
    char::from_digit((code - first) % 10, 10)
}

/// Keep separators only between decimal digits, including in the exponent.
/// The syntax of the normalized number is checked by the float parser.
pub fn parse_float(text: &str) -> Option<f64> {
    let text = text.trim();
    if text.is_ascii() && !text.contains('_') {
        return text.parse().ok();
    }
    let mut ascii = String::with_capacity(text.len());
    let mut separator = false;
    for c in text.chars() {
        if let Some(digit) = decimal_digit(c) {
            ascii.push(digit);
            separator = false;
        } else if separator {
            return None;
        } else if c == '_' {
            if !ascii.as_bytes().last().is_some_and(u8::is_ascii_digit) {
                return None;
            }
            separator = true;
        } else {
            ascii.push(c);
        }
    }
    if separator {
        None
    } else {
        ascii.parse().ok()
    }
}

/// Convert numeric JSON values and strings to floats. Defaults for missing
/// keys or falsey values are the caller's choice, not part of conversion.
pub fn coerce_json_float(value: &Value) -> Option<f64> {
    match value {
        Value::Bool(v) => Some(f64::from(u8::from(*v))),
        Value::String(s) => parse_float(s),
        _ => value.as_f64(),
    }
}

/// Parse an integer with underscores between decimal digits and digits from
/// Unicode Nd sets, but not other numeral characters such as ² or Ⅳ.
pub fn parse_decimal_integer(text: &str) -> Option<Value> {
    let text = text.trim();
    if text.len() <= 20 {
        if let Ok(value) = text.parse::<i64>() {
            return Some(Value::from(value));
        }
    }
    let negative = text.starts_with('-');
    let digits = text.strip_prefix(['+', '-']).unwrap_or(text);
    // Count digits before removing leading zeroes; exclude signs and separators.
    let mut ascii = String::with_capacity(digits.len().min(MAX_INTEGER_DIGITS));
    let mut after_digit = false;
    for c in digits.chars() {
        if c == '_' && after_digit {
            after_digit = false;
            continue;
        }
        if ascii.len() == MAX_INTEGER_DIGITS {
            return None;
        }
        ascii.push(decimal_digit(c)?);
        after_digit = true;
    }
    if !after_digit {
        return None;
    }
    let canonical = ascii.trim_start_matches('0');
    if canonical.is_empty() {
        return Some(Value::from(0));
    }
    // Parse the canonical JSON integer itself, never a float approximation.
    if negative {
        format!("-{canonical}").parse::<serde_json::Number>()
    } else {
        canonical.parse::<serde_json::Number>()
    }
    .ok()
    .map(Value::Number)
}

/// Enforce the decimal digit budget on integer tokens inside JSON.
/// Quoted digits and decimal or exponential forms are not integer tokens.
fn check_integer_digits(value: &Value) -> serde_json::Result<()> {
    match value {
        Value::Number(number) => {
            let digits = number.as_str().trim_start_matches('-');
            if digits.len() > MAX_INTEGER_DIGITS && digits.bytes().all(|c| c.is_ascii_digit()) {
                return Err(serde::de::Error::custom(format!(
                    "Exceeds the limit ({MAX_INTEGER_DIGITS} digits) for integer string conversion: value has {} digits; use sys.set_int_max_str_digits() to increase the limit",
                    digits.len()
                )));
            }
        }
        Value::Object(map) => map.values().try_for_each(check_integer_digits)?,
        Value::Array(items) => items.iter().try_for_each(check_integer_digits)?,
        _ => {}
    }
    Ok(())
}

/// Read a JSON value, enforcing the persisted format's integer digit limit.
pub fn loads_strict(text: &str) -> serde_json::Result<Value> {
    let value = serde_json::from_str(text)?;
    if text.len() > MAX_INTEGER_DIGITS {
        check_integer_digits(&value)?;
    }
    Ok(value)
}

/// Normalize newlines before parsing, and report line, column, and character
/// offsets relative to the normalized text when a saved file is invalid.
pub fn loads_file_text(text: &str) -> Result<Value, String> {
    let normalized;
    let text = if text.contains('\r') {
        normalized = text.replace("\r\n", "\n").replace('\r', "\n");
        normalized.as_str()
    } else {
        text
    };
    loads_strict(text).map_err(|error| decode_error_text(text, &error))
}

/// json.loads(bytes) detects UTF-8/16/32, whereas json.loads(str) rejects
/// a leading BOM. Only callers that read a binary archive or HTTP body
/// should opt in; configuration files use read_text(encoding="utf-8").
pub fn loads_bytes_strict(bytes: &[u8]) -> serde_json::Result<Value> {
    use serde::de::Error;
    let (data, width, little) = match bytes {
        [0x00, 0x00, 0xfe, 0xff, tail @ ..] => (tail, 4, false),
        [0xff, 0xfe, 0x00, 0x00, tail @ ..] => (tail, 4, true),
        [0xfe, 0xff, tail @ ..] => (tail, 2, false),
        [0xff, 0xfe, tail @ ..] => (tail, 2, true),
        [0xef, 0xbb, 0xbf, tail @ ..] => (tail, 1, false),
        [0, 0, _, _, ..] => (bytes, 4, false),
        [0, _, _, _, ..] | [0, _] => (bytes, 2, false),
        [_, 0, 0, 0, ..] => (bytes, 4, true),
        [_, 0, _, _, ..] | [_, 0] => (bytes, 2, true),
        _ => (bytes, 1, false),
    };
    if width == 1 {
        let value = serde_json::from_slice(data)?;
        if data.len() > MAX_INTEGER_DIGITS {
            check_integer_digits(&value)?;
        }
        return Ok(value);
    }
    if !data.len().is_multiple_of(width) {
        return Err(serde_json::Error::custom("truncated Unicode code unit"));
    }
    let text: String = if width == 2 {
        let units = data.chunks_exact(2).map(|pair| {
            let pair = [pair[0], pair[1]];
            if little {
                u16::from_le_bytes(pair)
            } else {
                u16::from_be_bytes(pair)
            }
        });
        char::decode_utf16(units)
            .collect::<Result<_, _>>()
            .map_err(serde_json::Error::custom)?
    } else {
        data.chunks_exact(4)
            .map(|unit| {
                let unit = [unit[0], unit[1], unit[2], unit[3]];
                let code = if little {
                    u32::from_le_bytes(unit)
                } else {
                    u32::from_be_bytes(unit)
                };
                char::from_u32(code)
                    .ok_or_else(|| serde_json::Error::custom("invalid UTF-32 code point"))
            })
            .collect::<serde_json::Result<_>>()?
    };
    loads_strict(&text)
}

/// Preserve the original parse error even when a repaired input also fails.
pub fn loads_lenient(text: &str) -> serde_json::Result<Value> {
    match loads_strict(text) {
        Ok(value) => Ok(value),
        Err(raw_error) if raw_error.is_data() => Err(raw_error),
        Err(raw_error) => {
            let fixed = fix_invalid_json_escapes(text);
            if fixed == text {
                return Err(raw_error);
            }
            loads_strict(&fixed).map_err(|e| if e.is_data() { e } else { raw_error })
        }
    }
}

pub fn extract_json(text: &str) -> Option<Value> {
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    match loads_strict(text) {
        Ok(value) => return Some(value),
        Err(error) if error.is_data() => return None,
        Err(_) => {}
    }
    for (index, _) in text.match_indices(['[', '{']) {
        let mut decoder = Deserializer::from_str(&text[index..]);
        if let Ok(value) = Value::deserialize(&mut decoder) {
            if text.len() > MAX_INTEGER_DIGITS {
                check_integer_digits(&value).ok()?;
            }
            return Some(value);
        }
    }
    None
}

/// A streamed, partially formed call includes a JSON decode error string.
/// On failures only, replay the grammar to locate the first bad token rather
/// than the later byte at which serde ran out of input.
fn first_bad_token(text: &str) -> Option<(&'static str, usize)> {
    type ErrAt = (&'static str, usize);
    struct Scanner<'a> {
        s: &'a [u8],
        i: usize,
    }
    impl Scanner<'_> {
        fn ch(&self) -> Option<u8> {
            self.s.get(self.i).copied()
        }
        fn eat(&mut self, c: u8) -> bool {
            if self.ch() == Some(c) {
                self.i += 1;
                true
            } else {
                false
            }
        }
        fn ws(&mut self) {
            while matches!(self.ch(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
                self.i += 1;
            }
        }
        fn string(&mut self) -> Result<(), ErrAt> {
            let start = self.i;
            self.i += 1;
            while let Some(c) = self.ch() {
                self.i += 1;
                match c {
                    b'"' => return Ok(()),
                    b'\\' => match self.ch() {
                        Some(b'"' | b'/' | b'\\' | b'b' | b'f' | b'n' | b'r' | b't') => self.i += 1,
                        Some(b'u') => {
                            if !self
                                .s
                                .get(self.i + 1..self.i + 5)
                                .is_some_and(|s| s.iter().all(u8::is_ascii_hexdigit))
                            {
                                return Err(("Invalid \\uXXXX escape", self.i));
                            }
                            self.i += 5;
                        }
                        None => break,
                        _ => return Err(("Invalid \\escape", self.i - 1)),
                    },
                    0..=31 => return Err(("Invalid control character at", self.i - 1)),
                    _ => {}
                }
            }
            Err(("Unterminated string starting at", start))
        }
        fn value(&mut self, depth: usize) -> Result<(), ErrAt> {
            self.ws();
            if depth > 256 {
                return Err(("Maximum nesting depth exceeded", self.i));
            }
            if self.ch() == Some(b'"') {
                return self.string();
            }
            let object = self.eat(b'{');
            if object || self.eat(b'[') {
                let close = if object { b'}' } else { b']' };
                self.ws();
                if self.eat(close) {
                    return Ok(());
                }
                loop {
                    self.ws();
                    if object {
                        if self.ch() != Some(b'"') {
                            return Err((
                                "Expecting property name enclosed in double quotes",
                                self.i,
                            ));
                        }
                        self.string()?;
                        self.ws();
                        if !self.eat(b':') {
                            return Err(("Expecting ':' delimiter", self.i));
                        }
                    }
                    self.value(depth + 1)?;
                    self.ws();
                    if self.eat(close) {
                        return Ok(());
                    }
                    if !self.eat(b',') {
                        return Err(("Expecting ',' delimiter", self.i));
                    }
                }
            }
            static NUMBER: LazyLock<regex::bytes::Regex> = LazyLock::new(|| {
                regex::bytes::Regex::new(r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
                    .unwrap()
            });
            if let Some(number) = NUMBER.find(&self.s[self.i..]) {
                self.i += number.end();
                return Ok(());
            }
            for token in ["true", "false", "null"] {
                if self.s[self.i..].starts_with(token.as_bytes()) {
                    self.i += token.len();
                    return Ok(());
                }
            }
            Err(("Expecting value", self.i))
        }
    }
    let mut scanner = Scanner {
        s: text.as_bytes(),
        i: 0,
    };
    if let Err(e) = scanner.value(0) {
        return Some(e);
    }
    scanner.ws();
    (scanner.i < scanner.s.len()).then_some(("Extra data", scanner.i))
}

pub fn decode_error_text(text: &str, error: &serde_json::Error) -> String {
    if error.is_data() {
        return error.to_string();
    }
    if text.starts_with('\u{feff}') {
        return "Unexpected UTF-8 BOM (decode using utf-8-sig): line 1 column 1 (char 0)".into();
    }
    let Some((message, offset)) = first_bad_token(text) else {
        return error.to_string();
    };
    let prefix = &text[..offset];
    let pos = prefix.chars().count();
    let line = 1 + prefix.matches('\n').count();
    let column = 1 + prefix.rsplit('\n').next().unwrap_or("").chars().count();
    format!("{message}: line {line} column {column} (char {pos})")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn binary_json_detects_unicode_without_weakening_text_decoding() {
        let data = r#"{"note":"Ё😀"}"#;
        let bom = format!("\u{feff}{data}");
        assert!(loads_strict(&bom).is_err());
        assert_eq!(
            loads_file_text(&bom).unwrap_err(),
            "Unexpected UTF-8 BOM (decode using utf-8-sig): line 1 column 1 (char 0)"
        );
        assert_eq!(
            loads_file_text("{\r\n\"я\": ]").unwrap_err(),
            "Expecting value: line 2 column 6 (char 7)"
        );
        let expected = json!({"note": "Ё😀"});
        for source in [data, &bom] {
            assert_eq!(loads_bytes_strict(source.as_bytes()).unwrap(), expected);
            for bytes in [
                source
                    .encode_utf16()
                    .flat_map(u16::to_be_bytes)
                    .collect::<Vec<_>>(),
                source.encode_utf16().flat_map(u16::to_le_bytes).collect(),
                source
                    .chars()
                    .flat_map(|c| (c as u32).to_be_bytes())
                    .collect(),
                source
                    .chars()
                    .flat_map(|c| (c as u32).to_le_bytes())
                    .collect(),
            ] {
                assert_eq!(loads_bytes_strict(&bytes).unwrap(), expected);
                assert!(loads_bytes_strict(&bytes[..bytes.len() - 1]).is_err());
            }
        }
        assert!(loads_bytes_strict("9".repeat(MAX_INTEGER_DIGITS + 1).as_bytes()).is_err());
    }
    #[test]
    fn numeric_strings_accept_decimal_digits_and_only_interior_separators() {
        assert_eq!(parse_float("  +１_٢.٣_４e-０_２ "), Some(0.1234));
        assert_eq!(parse_decimal_integer("-０１_٢"), Some(json!(-12)));
        for invalid in ["7_", "2_.0", "1._3", "7__2", "4_e1", "3e_2", "²", "Ⅳ"] {
            assert_eq!(parse_float(invalid), None, "{invalid:?}");
            assert_eq!(parse_decimal_integer(invalid), None, "{invalid:?}");
        }
    }
    #[test]
    fn escapes_are_consumed_in_order() {
        let src = r#""\q\uAB\u00e9\n\\q\/\"""#;
        assert_eq!(fix_invalid_json_escapes(src), r#""quAB\u00e9\n\\q\/\"""#);
        assert_eq!(loads_lenient(src).unwrap(), json!("quABé\n\\q/\""));
        assert_eq!(fix_invalid_json_escapes("a\\"), "a\\");
        let broken = r#"{"x":"\q",}"#;
        assert_eq!(
            loads_lenient(broken).unwrap_err().to_string(),
            serde_json::from_str::<Value>(broken)
                .unwrap_err()
                .to_string()
        );
    }
    #[test]
    fn prose_scans_only_arrays_and_objects() {
        assert_eq!(extract_json("   "), None);
        assert_eq!(extract_json("3"), Some(json!(3)));
        assert_eq!(extract_json("not 3"), None);
        assert_eq!(extract_json("α {oops [1,2] and {}"), Some(json!([1, 2])));
        assert_eq!(extract_json(r#"text {"x":"\q"}"#), None);
    }
}
