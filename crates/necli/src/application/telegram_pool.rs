use crate::core::{
    model_mapper::string_repr,
    models::{
        telegram::{TelegramBot, TelegramOwner, TelegramPoolEntry},
        usage::int_value,
    },
    ports::telegram_pool::{TelegramLease, TelegramPoolRepository},
};
use std::sync::Arc;

#[derive(Clone)]
pub struct TelegramPoolService {
    pub repository: Arc<dyn TelegramPoolRepository>,
    pub instance_id: String,
    pub pid: i64,
    pub workdir: String,
}
fn parse_bot<'a>(token: &'a str, error: &str) -> Result<(i64, &'a str), String> {
    let (prefix, secret) = token.split_once(':').ok_or(error)?;
    let bot_id = prefix.parse::<i64>().map_err(|_| error)?;
    if secret.is_empty() || !prefix.bytes().all(|b| b.is_ascii_digit()) || bot_id <= 0 {
        return Err(error.into());
    }
    Ok((bot_id, prefix))
}
fn parse_chat(value: &str) -> Result<Option<i64>, String> {
    let value = value.trim();
    if value.is_empty() {
        return Ok(None);
    }
    int_value(&value.into()).map(Some).ok_or_else(|| {
        format!(
            "invalid literal for int() with base 10: {}",
            string_repr(value)
        )
    })
}
impl TelegramPoolService {
    pub fn list_bots(&self) -> Result<Vec<TelegramPoolEntry>, String> {
        self.repository.list_bots()
    }
    pub fn save(&self, token: &str, name: &str, chat_id: &str) -> Result<(), String> {
        let token = token.trim();
        let (bot_id, prefix) = parse_bot(token, "Invalid bot token")?;
        let chat_id = parse_chat(chat_id)?;
        if chat_id == Some(0) {
            return Err("Chat ID must not be zero".into());
        }
        let name = name.trim();
        self.repository.save(TelegramBot {
            bot_id,
            name: if name.is_empty() { prefix } else { name }.into(),
            token: token.into(),
            chat_id,
        })
    }
    pub fn delete(&self, bot_id: i64) -> Result<(), String> {
        self.repository.delete(bot_id)
    }
    pub fn acquire(&self, bot_id: i64) -> Result<Option<Arc<dyn TelegramLease>>, String> {
        self.repository.acquire(
            bot_id,
            TelegramOwner {
                instance_id: self.instance_id.clone(),
                pid: self.pid,
                workdir: self.workdir.clone(),
                state: "connecting".into(),
            },
        )
    }
    pub fn migrate(&self, token: &str, chat_id: &str) -> Result<(), String> {
        let token = token.trim();
        let bot = if token.is_empty() {
            None
        } else {
            let (bot_id, prefix) = parse_bot(token, "Invalid legacy bot token")?;
            Some(TelegramBot {
                bot_id,
                name: prefix.into(),
                token: token.into(),
                chat_id: parse_chat(chat_id)?,
            })
        };
        self.repository.migrate(bot)
    }
}
