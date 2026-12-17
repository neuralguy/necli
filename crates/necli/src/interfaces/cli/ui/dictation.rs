use super::{dependencies::UiDependencies, keybindings::DEFAULT_KEYBINDS, shell_contracts::Buffer};
use serde_json::{json, Value};
use std::time::Instant;
use tokio::{
    sync::{mpsc, watch},
    task::JoinHandle,
};

#[derive(Default)]
pub struct Dictation {
    stop: Option<watch::Sender<bool>>,
    task: Option<JoinHandle<()>>,
    started: Option<Instant>,
    generation: u64,
    sequence: u64,
    pending: String,
}
pub enum DictationEvent {
    Transcribing(u64),
    Complete {
        sequence: u64,
        generation: u64,
        text: String,
    },
    Failed {
        sequence: u64,
        key: &'static str,
        error: Option<String>,
    },
}
impl Dictation {
    pub fn recording(&self) -> bool {
        self.stop.as_ref().is_some_and(|stop| !*stop.borrow())
    }
    pub fn draft_submitted(&mut self) {
        self.generation = self.generation.wrapping_add(1);
    }
    pub fn status(&self, ui: &UiDependencies) -> String {
        let localization = ui.localization();
        let keys = ui.settings.get("keybinds", json!({}));
        let shortcut = keys
            .get("dictation")
            .and_then(Value::as_str)
            .unwrap_or_else(|| {
                DEFAULT_KEYBINDS
                    .iter()
                    .find(|(name, _)| *name == "dictation")
                    .unwrap()
                    .1
            });
        let (key, args) = if self.recording() {
            let elapsed = self
                .started
                .map(|start| start.elapsed().as_secs())
                .unwrap_or_default();
            (
                "dictation.recording",
                json!({"elapsed":format!("{:02}:{:02}",elapsed/60,elapsed%60),"shortcut":shortcut}),
            )
        } else if self.task.is_some() {
            ("dictation.transcribing", json!({}))
        } else if !self.pending.is_empty() {
            ("dictation.ready", json!({"shortcut":shortcut}))
        } else {
            return String::new();
        };
        localization
            .t(key, args.as_object().unwrap())
            .unwrap_or_default()
    }

    pub fn toggle(
        &mut self,
        ui: &UiDependencies,
        buffer: &mut Buffer,
        results: mpsc::UnboundedSender<DictationEvent>,
    ) -> Option<&'static str> {
        if let Some(stop) = &self.stop {
            let _ = stop.send(true);
            return None;
        }
        if !self.pending.is_empty() {
            if buffer.text().trim_start().starts_with(['/', '!']) {
                return Some("dictation.command_draft");
            }
            insert_transcript(buffer, &std::mem::take(&mut self.pending), ui);
            return None;
        }
        let (Some(record), Some(transcribe)) =
            (ui.record_audio.clone(), ui.transcribe_audio.clone())
        else {
            return None;
        };
        let api_key = ui
            .settings
            .get("groq_transcription_api_key", "".into())
            .as_str()
            .unwrap_or_default()
            .trim()
            .to_owned();
        if api_key.is_empty() {
            return Some("dictation.no_key");
        }
        let (stop, receiver) = watch::channel(false);
        self.started = Some(Instant::now());
        self.stop = Some(stop.clone());
        self.sequence = self.sequence.wrapping_add(1);
        let sequence = self.sequence;
        let generation = self.generation;
        self.task = Some(tokio::spawn(async move {
            let report = |key, error| DictationEvent::Failed {
                sequence,
                key,
                error,
            };
            let audio = match record(receiver).await {
                Ok(audio) if !audio.is_empty() => audio,
                Ok(_) => {
                    let _ = results.send(report("dictation.no_audio", None));
                    return;
                }
                Err(e) => {
                    let key = if e.to_lowercase().contains("unsupported") {
                        "dictation.unsupported"
                    } else if e.contains("pw-record") && e.to_lowercase().contains("not found") {
                        "dictation.recorder_missing"
                    } else {
                        "dictation.capture_failed"
                    };
                    let _ = results.send(report(key, Some(e)));
                    return;
                }
            };
            let _ = stop.send(true);
            let _ = results.send(DictationEvent::Transcribing(sequence));
            let event = match transcribe(api_key, audio).await {
                Ok(text) if !text.trim().is_empty() => DictationEvent::Complete {
                    sequence,
                    generation,
                    text,
                },
                Ok(_) => report("dictation.no_speech", None),
                Err(_) => report("dictation.transcription_failed", None),
            };
            let _ = results.send(event);
        }));
        None
    }
    pub fn event(
        &mut self,
        event: DictationEvent,
        ui: &UiDependencies,
        buffer: &mut Buffer,
        overlay: bool,
    ) -> (Option<&'static str>, Option<String>) {
        let sequence = match &event {
            DictationEvent::Transcribing(n) => *n,
            DictationEvent::Complete { sequence, .. } | DictationEvent::Failed { sequence, .. } => {
                *sequence
            }
        };
        if sequence != self.sequence {
            return (None, None);
        }
        if matches!(event, DictationEvent::Transcribing(_)) {
            return (None, None);
        }
        self.stop = None;
        self.task.take();
        self.started = None;
        match event {
            DictationEvent::Complete {
                generation, text, ..
            } => {
                if generation != self.generation
                    || overlay
                    || buffer.text().trim_start().starts_with(['/', '!'])
                {
                    self.pending = text;
                } else {
                    insert_transcript(buffer, &text, ui);
                }
                (None, None)
            }
            DictationEvent::Failed { key, error, .. } => (Some(key), error),
            DictationEvent::Transcribing(_) => (None, None),
        }
    }
    pub fn cancel(&mut self) -> Option<JoinHandle<()>> {
        self.pending.clear();
        self.sequence = self.sequence.wrapping_add(1);
        if let Some(stop) = self.stop.take() {
            let _ = stop.send(true);
        }
        self.started = None;
        let task = self.task.take();
        if let Some(task) = &task {
            task.abort();
        }
        task
    }
    pub async fn close(&mut self) {
        if let Some(task) = self.cancel() {
            let _ = task.await;
        }
    }
}

pub fn insert_transcript(buffer: &mut Buffer, text: &str, ui: &UiDependencies) {
    if text.is_empty() {
        return;
    }
    let pos = buffer.cursor_byte();
    let before = &buffer.text()[..pos];
    let after = &buffer.text()[pos..];
    let mut text = if before.trim().is_empty() && text.starts_with(['/', '!']) {
        let name = ui
            .localization()
            .t("dictation.transcript", &Default::default())
            .unwrap_or_else(|_| "Transcript".into());
        format!("{name}: {text}")
    } else {
        text.into()
    };
    if before
        .chars()
        .next_back()
        .is_some_and(|c| !c.is_whitespace())
        && text.chars().next().is_some_and(char::is_alphanumeric)
    {
        text.insert(0, ' ');
    }
    if after.chars().next().is_some_and(|c| !c.is_whitespace())
        && text.chars().next_back().is_some_and(char::is_alphanumeric)
    {
        text.push(' ');
    }
    buffer.insert_text(&text);
}
