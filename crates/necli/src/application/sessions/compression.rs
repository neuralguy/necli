use super::session::{now, CompressionRecord, Session};
use crate::core::model_mapper::{value_text, truthy};
use indexmap::IndexSet;

pub struct CompressionService<'a> {
    pub session: &'a mut Session,
}
impl<'a> CompressionService<'a> {
    pub fn new(session: &'a mut Session) -> Self {
        Self { session }
    }
    pub fn build_compress_text(&self, upto_index: Option<i64>) -> Result<String, String> {
        let session = &self.session;
        let start = session.active_start_index()?;
        let end = upto_index.unwrap_or(session.messages.len() as i64);
        if end < start as i64 || end > session.messages.len() as i64 {
            return Err(format!("compression end index out of active range: {end}"));
        }
        let mut parts = vec![];
        if let Some(c) = session.latest_compression() {
            parts.push(format!("SUMMARY:\n{}", c.summary));
        } else {
            let legacy = session.legacy_compression_summary()?;
            if !legacy.is_empty() {
                parts.push(format!("SUMMARY:\n{legacy}"));
            }
        }
        let mut paths = IndexSet::new();
        for message in &session.messages[start..end as usize] {
            let label = match message.role.as_str() {
                "user" => {
                    for attachment in message.attachments()? {
                        if let Some(path) = attachment.get("path").filter(|p| truthy(p)) {
                            paths.insert(value_text(path));
                        }
                    }
                    "USER"
                }
                "assistant" => "ASSISTANT",
                _ => continue,
            };
            parts.push(format!("{label}:\n{}", message.content()?));
        }
        let mut text = parts.join("\n\n---\n\n");
        if text.chars().count() > 150_000 {
            let first = text.char_indices().nth(75_000).unwrap().0;
            let last = text.char_indices().rev().nth(74_999).unwrap().0;
            text = format!(
                "{}\n\n[... middle truncated ...]\n\n{}",
                &text[..first],
                &text[last..]
            );
        }
        if !paths.is_empty() {
            text.push_str("\n\n## Attached files");
            for path in paths {
                text.push_str("\n- ");
                text.push_str(&path);
            }
        }
        Ok(text)
    }
    pub fn compress_reset(&mut self, compressed_text: &str, model: &str) -> Result<(), String> {
        if self.session.messages.is_empty() {
            return Err("cannot compress an empty session".into());
        }
        self._record(
            compressed_text,
            self.session.messages.len() as i64,
            model,
            "full",
        )?;
        Ok(())
    }
    pub fn compress_reset_partial(
        &mut self,
        compressed_text: &str,
        tail_index: i64,
        model: &str,
    ) -> Result<i64, String> {
        if tail_index <= 0 {
            self.compress_reset(compressed_text, model)?;
            return Ok(0);
        }
        self._record(compressed_text, tail_index, model, "partial")
    }
    pub fn _record(
        &mut self,
        compressed_text: &str,
        tail_index: i64,
        model: &str,
        compression_type: &str,
    ) -> Result<i64, String> {
        let session = &mut self.session;
        let start = session.active_start_index()?;
        let range_error =
            || format!("partial compression boundary out of active range: {tail_index}");
        if tail_index <= 0 || tail_index > session.messages.len() as i64 {
            return Err(range_error());
        }
        let tail = tail_index as usize;
        if tail < session.messages.len() && session.messages[tail].role != "user" {
            return Err("partial compression tail must start at a user round".into());
        }
        let through = &session.messages[tail - 1].id;
        if session.latest_compression().is_some_and(|c| {
            c.through_message_id == *through && c.round_count == session.message_count()
        }) {
            return Err("no new messages to compress".into());
        }
        if tail <= start {
            return Err(range_error());
        }
        let record = CompressionRecord::new(
            compressed_text,
            through,
            compression_type,
            session.message_count(),
            model,
            None,
            None,
        )?;
        session.compressions.push(record);
        if let Err(e) = session.validate_compressions() {
            session.compressions.pop();
            return Err(e);
        }
        session.compression_error = None;
        *session._cost_cache.get_mut() = None;
        session.last_provider_input = 0;
        session.updated_at = now();
        Ok(session.messages[start..tail]
            .iter()
            .filter(|m| m.role == "user" && !m.synthetic)
            .count() as i64)
    }
}
