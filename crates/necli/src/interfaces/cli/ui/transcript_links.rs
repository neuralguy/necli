//! Links are typed annotations, never escape codes inside untrusted text.
use super::text_layout::visible_width;
use crate::infrastructure::persistence::settings_store::FileStamp;
use ratatui::buffer::Buffer;
use std::{
    fs,
    path::{Path, PathBuf},
};
use unicode_segmentation::UnicodeSegmentation;

#[derive(Clone, Debug)]
pub(crate) struct LocalFileLink {
    path: PathBuf,
    stamp: FileStamp,
    uri: url::Url,
}

impl LocalFileLink {
    /// The caller must already have proved the file belongs to this action
    /// and owner. This constructor encodes the destination and checks that
    /// it is a local regular file at that exact canonical location.
    pub(crate) fn from_verified_path(path: &Path) -> Option<Self> {
        if !path.is_absolute() || clean(path.to_str()?).is_none() {
            return None;
        }
        let canonical = path.canonicalize().ok()?;
        if canonical != path || !fs::symlink_metadata(path).ok()?.is_file() {
            return None;
        }
        let uri = url::Url::from_file_path(path).ok()?;
        if uri.scheme() != "file" || uri.host_str().is_some() || clean(uri.as_str()).is_none() {
            return None;
        }
        Some(Self {
            path: canonical,
            stamp: FileStamp::read(path).ok()?,
            uri,
        })
    }

    pub(crate) fn from_verified_snapshot(path: &Path, stamp: FileStamp) -> Option<Self> {
        Self::from_verified_path(path).filter(|link| link.stamp == stamp)
    }

    fn current_uri(&self) -> Option<&str> {
        (fs::symlink_metadata(&self.path).is_ok_and(|m| m.is_file())
            && FileStamp::read(&self.path).ok() == Some(self.stamp)
            && self.path.canonicalize().ok().as_ref() == Some(&self.path))
        .then_some(self.uri.as_str())
    }
}

fn clean(s: &str) -> Option<&str> {
    (!s.is_empty() && !s.chars().any(|c| c.is_control() || matches!(c,
        '\u{061c}' | '\u{200e}' | '\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}'
    ))).then_some(s)
}

#[derive(Clone, Debug)]
#[doc(hidden)]
pub struct TranscriptLink {
    pub(super) row: usize,
    pub(super) column: usize,
    label: String,
    target: LocalFileLink,
}
impl TranscriptLink {
    pub(crate) fn new(
        row: usize,
        column: usize,
        label: &str,
        target: LocalFileLink,
    ) -> Option<Self> {
        Some(Self {
            row,
            column,
            label: clean(label)?.to_owned(),
            target,
        })
    }

    // Refuse to link a different label if the layout changed after the
    // producer measured the row, e.g. because of clipping or a resize.
    pub fn at_cells<'a>(&'a self, rows: &Buffer, y: u16) -> Option<(u16, u16, &'a str)> {
        let start = u16::try_from(self.column).ok()?;
        let mut x = start;
        for g in self.label.graphemes(true) {
            let width = u16::try_from(visible_width(g)).ok()?.max(1);
            let end = x.checked_add(width)?;
            if end > rows.area.width || rows[(x, y)].symbol() != g {
                return None;
            }
            x = end;
        }
        Some((start, x, self.target.current_uri()?))
    }
}

/// A styled transcript fragment with independently verified display anchors.
/// Plain ANSI text never gains authority to produce OSC sequences.
#[derive(Clone, Debug, Default)]
pub struct TranscriptBlock {
    pub(crate) text: String,
    pub(super) links: Vec<TranscriptLink>,
}

impl TranscriptBlock {
    pub(crate) fn plain(text: String) -> Self {
        Self {
            text,
            links: Vec::new(),
        }
    }

    pub(crate) fn link(&mut self, row: usize, column: usize, label: &str, target: LocalFileLink) {
        if let Some(link) = TranscriptLink::new(row, column, label, target) {
            self.links.push(link);
        }
    }

    pub(crate) fn prepend_blank(&mut self) {
        self.text.insert(0, '\n');
        for link in &mut self.links {
            link.row += 1;
        }
    }

    pub(crate) fn has_links(&self) -> bool {
        !self.links.is_empty()
    }
}

pub(crate) struct ImageLink {
    pub start: usize,
    pub label: String,
    pub target: LocalFileLink,
}

pub(crate) fn clipboard_links(
    text: &str,
    attachments: &[serde_json::Value],
    directory: &Path,
) -> Vec<ImageLink> {
    use crate::interfaces::shared::clipboard_images::{
        owned_image, ClipboardIdentity, ImageMarker, HISTORY_MARKER,
    };
    let mut links: Vec<_> = attachments
        .iter()
        .filter_map(|record| {
            if !record.get("is_image")?.as_bool()? {
                return None;
            }
            let mark: ImageMarker =
                serde_json::from_value(record.get(HISTORY_MARKER)?.clone()).ok()?;
            if !mark.matches(text) {
                return None;
            }
            let path = Path::new(record.get("path")?.as_str()?);
            let canonical = owned_image(directory, path)?;
            if ClipboardIdentity::read(directory, path)? != mark.identity {
                return None;
            }
            let target = LocalFileLink::from_verified_path(&canonical)?;
            Some(ImageLink {
                start: mark.start,
                label: mark.label,
                target,
            })
        })
        .collect();
    links.sort_by_key(|link| link.start);
    if links
        .windows(2)
        .any(|p| p[0].start + p[0].label.len() > p[1].start)
    {
        return Vec::new();
    }
    links
}

pub(crate) fn session_clipboard_dir(id: &str) -> Option<PathBuf> {
    use crate::infrastructure::configuration::paths::{direct_child_path, SESSIONS_DIR};
    Some(direct_child_path(&SESSIONS_DIR, id)?.join("clipboard_images"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::interfaces::{
        cli::ui::{
            agent::{
                render_store::RenderStore,
                replay::{replay_owned, ReplayOptions},
                tool_view::ansi_rows_for_panel,
            },
            configuration::legacy_read::current_ui_settings,
            prompt::InputPrompt,
        },
        shared::clipboard_images::{ClipboardIdentity, ImageMarker, HISTORY_MARKER},
    };
    use ratatui::{
        layout::Rect,
        widgets::{Paragraph, Widget},
    };
    use serde_json::{json, Value};
    use sha2::{Digest, Sha256};

    const PNG: &[u8] = b"\x89PNG\r\n\x1a\nsynthetic media contents";

    struct Fixture {
        _dir: tempfile::TempDir,
        owner: PathBuf,
        path: PathBuf,
        message: String,
        record: Value,
    }
    impl Fixture {
        fn new() -> Self {
            let dir = tempfile::tempdir().unwrap();
            let owner = dir.path().join("chat # café").join("clipboard_images");
            fs::create_dir_all(&owner).unwrap();
            let path = owner.join("clip 1.png");
            fs::write(&path, PNG).unwrap();
            let message = "Literal [image1], питомец: [image1]".to_string();
            let marker = ImageMarker {
                start: message.rfind("[image1]").unwrap(),
                label: "[image1]".into(),
                body_sha256: Sha256::digest(message.as_bytes()).into(),
                identity: ClipboardIdentity::read(&owner, &path).unwrap(),
            };
            let record = json!({
                "name": "clip 1.png", "path": path, "is_image": true, (HISTORY_MARKER):marker,
            });
            Self {
                _dir: dir,
                owner,
                path,
                message,
                record,
            }
        }
        fn links(&self) -> Vec<ImageLink> {
            clipboard_links(
                &self.message,
                std::slice::from_ref(&self.record),
                &self.owner,
            )
        }
    }

    #[test]
    fn exact_marker_uses_local_encoded_uri_without_linking_a_lookalike() {
        let f = Fixture::new();
        let links = f.links();
        assert_eq!(links.len(), 1);
        let b = InputPrompt::echo_submitted_with_links(
            current_ui_settings().as_ref(),
            &f.message,
            "",
            "agent",
            "",
            80,
            &links,
        );
        assert_eq!(b.links.len(), 1);
        assert_eq!(b.text.matches("\x1b[4m[image1]\x1b[24m").count(), 1);
        let line = &b.links[0];
        let rows = ansi_rows_for_panel(&b.text);
        let area = Rect::new(0, 0, 80, rows.len() as u16);
        let mut cells = Buffer::empty(area);
        Paragraph::new(ratatui::text::Text::from(rows)).render(area, &mut cells);
        let (first, last, uri) = line.at_cells(&cells, line.row as u16).unwrap();
        assert_eq!(last - first, "[image1]".len() as u16);
        assert!(first as usize > f.message.find("[image1]").unwrap());
        assert!(
            uri.contains("chat%20%23%20caf%C3%A9/clipboard_images/clip%201.png"),
            "{uri}"
        );
        assert!(!b.text.contains("\x1b]8;")); // Typed only; no raw terminal commands.
    }

    #[test]
    fn image_link_moves_intact_to_the_next_row() {
        let f = Fixture::new();
        let settings = current_ui_settings();
        let prefix = InputPrompt::mode_prefix(settings.as_ref(), "agent");
        let links = f.links();
        let width = visible_width(&prefix) + visible_width(&f.message) - 1;
        let block = InputPrompt::echo_submitted_with_links(
            settings.as_ref(),
            &f.message,
            "",
            "agent",
            "",
            width,
            &links,
        );
        let rows = ansi_rows_for_panel(&block.text);
        assert_eq!(
            rows[1].to_string().trim_end(),
            format!("{prefix}Literal [image1], питомец:")
        );
        assert_eq!(rows[2].to_string().trim_end(), "[image1]");
        assert_eq!(block.links.len(), 1);
        assert_eq!((block.links[0].row, block.links[0].column), (2, 0));

        let mut store = RenderStore::default();
        let payload = json!({"text": f.message, "clipboard": [f.record]});
        store
            .add("user", payload.as_object().unwrap().clone())
            .unwrap();
        let options = ReplayOptions {
            width,
            ..Default::default()
        };
        let history = replay_owned(&store, &options, Some(&f.owner));
        assert_eq!(history[0].links.len(), 1);
        assert!(history[0].text.ends_with(&block.text));
    }

    #[test]
    fn old_unknown_moved_changed_or_foreign_attachments_stay_plain() {
        let mut f = Fixture::new();
        let foreign = f._dir.path().join("another-chat/clipboard_images");
        fs::create_dir_all(&foreign).unwrap();
        let foreign_file = foreign.join("clip 1.png");
        fs::copy(&f.path, &foreign_file).unwrap();
        assert!(clipboard_links(&f.message, std::slice::from_ref(&f.record), &foreign).is_empty());
        assert!(clipboard_links("[image1]", std::slice::from_ref(&f.record), &f.owner).is_empty());
        let mut legacy = f.record.clone();
        legacy.as_object_mut().unwrap().remove(HISTORY_MARKER);
        assert!(clipboard_links(&f.message, &[legacy], &f.owner).is_empty());
        assert!(
            clipboard_links(&f.message, &[f.record.clone(), f.record.clone()], &f.owner).is_empty()
        );

        let mut edited = PNG.to_vec();
        *edited.last_mut().unwrap() ^= 1;
        fs::write(&f.path, edited).unwrap();
        assert!(f.links().is_empty());
        fs::rename(&f.path, f.owner.join("moved.png")).unwrap();
        assert!(f.links().is_empty());

        // A stored path to identical bytes in a different chat is still not
        // an owned attachment of this message.
        f.record["path"] = json!(foreign_file);
        assert!(f.links().is_empty());
    }

    #[cfg(unix)]
    #[test]
    fn link_and_hash_checks_refuse_symlinks_and_executable_media() {
        use std::os::unix::fs::{symlink, PermissionsExt};
        let f = Fixture::new();
        fs::set_permissions(&f.path, fs::Permissions::from_mode(0o700)).unwrap();
        assert!(f.links().is_empty());
        fs::set_permissions(&f.path, fs::Permissions::from_mode(0o600)).unwrap();
        let actual = f.owner.join("other.png");
        fs::rename(&f.path, &actual).unwrap();
        symlink(&actual, &f.path).unwrap();
        assert!(f.links().is_empty());
    }
}
