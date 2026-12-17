use serde::{Deserialize, Serialize};
use std::path::PathBuf;

/// Store one shared bot identity and its authorized chat
#[derive(Clone, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct TelegramBot {
    pub bot_id: i64,
    pub name: String,
    pub token: String,
    pub chat_id: Option<i64>,
}

/// Identify the process holding a bot transport reservation
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct TelegramOwner {
    pub instance_id: String,
    pub pid: i64,
    pub workdir: String,
    pub state: String,
}

/// Describe a bot and its current exclusive ownership
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct TelegramPoolEntry {
    pub bot: TelegramBot,
    pub occupied: bool,
    pub owner: Option<TelegramOwner>,
}

/// Identify a Telegram file already saved in the receiving session
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct IncomingAttachment {
    pub path: PathBuf,
    pub name: String,
    pub is_image: bool,
}

/// Carry one accepted chat message and its attachments
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct IncomingMessage {
    pub text: String,
    pub chat_id: i64,
    pub user_id: i64,
    pub username: String,
    pub message_id: Option<i64>,
    pub attachments: Vec<IncomingAttachment>,
}

impl std::fmt::Debug for TelegramBot {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("TelegramBot")
            .field("bot_id", &self.bot_id)
            .field("name", &self.name)
            .field("chat_id", &self.chat_id)
            .finish()
    }
}

impl IncomingAttachment {
    pub fn to_history(&self) -> super::primitives::JsonMap {
        super::primitives::JsonMap::from_iter([
            ("name".into(), self.name.clone().into()),
            (
                "path".into(),
                self.path.to_string_lossy().into_owned().into(),
            ),
            (
                (if self.is_image {
                    "is_image"
                } else {
                    "uploaded_file"
                })
                .into(),
                true.into(),
            ),
        ])
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hides_token_and_keeps_attachment_kind() {
        let bot = TelegramBot {
            token: "sensitive".into(),
            ..Default::default()
        };
        assert!(!format!("{bot:?}").contains("sensitive"));
        let mut a = IncomingAttachment {
            path: "a".into(),
            name: "file".into(),
            is_image: false,
        };
        assert_eq!(a.to_history()["uploaded_file"], true);
        a.is_image = true;
        assert_eq!(a.to_history()["is_image"], true);
        assert!(a.to_history().get("uploaded_file").is_none());
    }
}
