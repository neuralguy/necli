//! Model-aware token estimates. The optional tokenizer never blocks use
//! of the application when compiled without its data tables.
use unicode_casefold::UnicodeCaseFold;

use parking_lot::Mutex;
use std::{collections::HashMap, sync::LazyLock};
#[cfg(feature = "tiktoken")]
use tiktoken_rs::CoreBPE;
pub const EXACT_TOKEN_CHARS: usize = 8000;
const CACHE_CAPACITY: usize = 512;
pub type Encoder<'a> = dyn Fn(&str, &str) -> usize + 'a;

#[derive(Default)]
struct ByEncoding {
    exact: HashMap<String, i64>,
    // Never put hashes and literal user strings in the same key space.
    ratios: HashMap<[u8; 16], f64>,
}

#[derive(Default)]
struct Measurements {
    entries: usize,
    ratios: usize,
    encodings: HashMap<String, ByEncoding>,
}

impl Measurements {
    fn for_insert(&mut self, name: &str) -> &mut ByEncoding {
        if self.entries >= CACHE_CAPACITY {
            self.encodings.clear();
            self.entries = 0;
            self.ratios = 0;
        }
        self.encodings.entry(name.to_owned()).or_default()
    }
}

#[derive(Default)]
pub struct TokenCaches {
    data: Mutex<Measurements>,
}
static CACHES: LazyLock<TokenCaches> = LazyLock::new(Default::default);
#[cfg(feature = "tiktoken")]
fn _get_encoding(name: &str) -> &'static CoreBPE {
    match name {
        "cl100k_base" => tiktoken_rs::cl100k_base_singleton(),
        "o200k_base" => tiktoken_rs::o200k_base_singleton(),
        _ => unreachable!("Only local model encodings are requested"),
    }
}

// A long message is estimated solely from its first 8,000 Unicode
// scalars and its total length. Hash only that prefix, not every growing
// suffix. Retain neither the whole message nor a copy of the sample.
fn sample_key(sample: &str) -> [u8; 16] {
    use blake2::{digest::consts::U16, Blake2b, Digest};
    Blake2b::<U16>::digest(sample.as_bytes()).into()
}

fn _is_model_family(model: &str, family: &str) -> bool {
    // Provider identifiers are normally ASCII. The full Unicode path keeps
    // casefold semantics for arbitrary display names.
    if model.is_ascii() {
        return family.is_empty()
            || model
                .as_bytes()
                .windows(family.len())
                .any(|part| part.eq_ignore_ascii_case(family.as_bytes()));
    }
    model.case_fold().collect::<String>().contains(family)
}

pub fn _count_gemini_heuristic(text: &str) -> i64 {
    let mut tokens = 0.;
    for c in text.chars() {
        tokens += match c {
            '0'..='9' => 0.7,
            '\x00'..='\x7f' if c.is_whitespace() || matches!(c, '\x1c'..='\x1f') => 0.1,
            '\x00'..='\x7f' => 0.25,
            '\u{0400}'..='\u{04ff}' => 0.6,
            '\u{4e00}'..='\u{9fff}' => 0.7,
            _ => 0.5,
        };
    }
    (tokens as i64).max(1)
}

impl TokenCaches {
    pub fn sizes(&self) -> (usize, usize) {
        let data = self.data.lock();
        (data.entries, data.ratios)
    }

    pub fn count(
        &self,
        text: &str,
        encoding_name: &str,
        encode: impl FnOnce(&str) -> usize,
    ) -> i64 {
        // No Unicode length scan on the common path. For non-ASCII text
        // over the byte limit, check the actual scalar count before slicing.
        if text.len() > EXACT_TOKEN_CHARS {
            let chars = text.chars().count();
            if chars > EXACT_TOKEN_CHARS {
                let sample = if text.as_bytes()[..EXACT_TOKEN_CHARS].is_ascii() {
                    &text[..EXACT_TOKEN_CHARS]
                } else {
                    let end = text.char_indices().nth(EXACT_TOKEN_CHARS).unwrap().0;
                    &text[..end]
                };
                let key = sample_key(sample);
                let cached = self
                    .data
                    .lock()
                    .encodings
                    .get(encoding_name)
                    .and_then(|c| c.ratios.get(&key))
                    .copied();
                let ratio = cached.unwrap_or_else(|| {
                    // Do not hold the global lock while loading a BPE or
                    // invoking a supplied (potentially reentrant) encoder.
                    let ratio = encode(sample) as f64 / EXACT_TOKEN_CHARS as f64;
                    let mut data = self.data.lock();
                    if data
                        .for_insert(encoding_name)
                        .ratios
                        .insert(key, ratio)
                        .is_none()
                    {
                        data.entries += 1;
                        data.ratios += 1;
                    }
                    ratio
                });
                return ((ratio * chars as f64) as i64).max(1);
            }
        }
        if let Some(total) = self
            .data
            .lock()
            .encodings
            .get(encoding_name)
            .and_then(|c| c.exact.get(text))
            .copied()
        {
            return total;
        }
        let total = encode(text) as i64;
        let mut data = self.data.lock();
        if data
            .for_insert(encoding_name)
            .exact
            .insert(text.to_owned(), total)
            .is_none()
        {
            data.entries += 1;
        }
        total
    }

    pub fn count_tokens(&self, text: &str, model: &str, encode: Option<&Encoder<'_>>) -> i64 {
        if text.is_empty() {
            return 0;
        }
        if _is_model_family(model, "gemini") {
            return _count_gemini_heuristic(text);
        }
        let name = if _is_model_family(model, "claude") {
            "cl100k_base"
        } else {
            "o200k_base"
        };
        let Some(encode) = encode else {
            return _count_gemini_heuristic(text);
        };
        self.count(text, name, |sample| encode(name, sample))
    }
}
pub fn count_tokens(text: &str, model: &str) -> i64 {
    #[cfg(feature = "tiktoken")]
    let encode: Option<&Encoder<'_>> =
        Some(&|name, sample| _get_encoding(name).encode_ordinary(sample).len());
    #[cfg(not(feature = "tiktoken"))]
    let encode = None;
    CACHES.count_tokens(text, model, encode)
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn model_family_fast_path_keeps_casefold_for_display_names() {
        for model in [
            "Claude Opus 5",
            "local/CLAUDE-3",
            "Модель ClaUde",
            "🧪claude",
        ] {
            assert!(_is_model_family(model, "claude"));
            assert!(!_is_model_family(model, "gemini"));
        }
        assert!(_is_model_family("GEMINI-3", "gemini"));
        assert!(!_is_model_family("gpt", "gemini"));
    }

    #[test]
    fn ratio_samples_end_at_unicode_boundaries_and_cache_the_same_count() {
        let cache = TokenCaches::default();
        let sample = "ё".repeat(EXACT_TOKEN_CHARS - 1) + "🙂";
        assert_eq!(cache.count(&sample, "test", |s| s.chars().count()), 8000);
        let text = sample.clone() + "尾";
        assert_eq!(
            cache.count(&text, "test", |s| {
                assert_eq!(s, sample);
                s.chars().count()
            }),
            8001
        );
        assert_eq!(cache.count(&text, "test", |_| panic!("cache miss")), 8001);
        assert_eq!(cache.sizes(), (2, 1));
    }

    #[test]
    fn growing_messages_share_measurements_but_not_counts_or_encodings() {
        let cache = TokenCaches::default();
        let sample = "界".repeat(EXACT_TOKEN_CHARS);
        assert_eq!(cache.count(&format!("{sample}x"), "a", |_| 4000), 4000);
        assert_eq!(
            cache.count(&format!("{sample}🙂🎈"), "a", |_| panic!(
                "re-encoded prefix"
            )),
            4001
        );
        assert_eq!(cache.count(&format!("{sample}🙂🎈"), "b", |_| 8000), 8002);
        assert_eq!(cache.count(&("x".repeat(8001)), "a", |_| 8000), 8001);
        assert_eq!(cache.sizes(), (3, 3));
    }

    #[test]
    fn long_digest_does_not_alias_literal_text() {
        use blake2::{digest::consts::U8, Blake2b, Digest};
        let cache = TokenCaches::default();
        let long = "x".repeat(EXACT_TOKEN_CHARS + 1);
        let old_key = format!("{:x}", Blake2b::<U8>::digest(long.as_bytes()));
        assert_eq!(cache.count(&long, "a", |_| 8000), 8001);
        assert_eq!(cache.count(&old_key, "a", |_| 3), 3);
        assert_eq!(cache.count(&old_key, "a", |_| panic!("cache miss")), 3);
    }

    #[test]
    fn heuristic_counts_characters_not_utf8_bytes() {
        assert_eq!(count_tokens("", ""), 0);
        assert_eq!(count_tokens("x", "GEMINI"), 1);
        assert_eq!(count_tokens("AAAA中国ЖЖ", "Gemini-3"), 3);
        assert_eq!(count_tokens("1234", "gemini"), 2);
    }
    #[cfg(feature = "tiktoken")]
    #[test]
    fn long_text_ratio_and_key() {
        let text = "я".repeat(9000);
        assert_eq!(sample_key(&text).len(), 16);
        let sample = "я".repeat(8000);
        let expected = (_get_encoding("cl100k_base").encode_ordinary(&sample).len() as f64 / 8000.
            * 9000.) as i64;
        assert_eq!(count_tokens(&text, "Claude"), expected);
        assert_eq!(count_tokens(&text, "Claude"), expected);
    }
}
