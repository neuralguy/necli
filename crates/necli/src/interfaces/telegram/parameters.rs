use super::{
    bridge::TelegramBridge,
    commands::{MenuResult, TelegramMenu},
    constants::{BUTTON_LABEL_LIMIT, MESSAGE_LIMIT},
    input::AskOptions,
    keyboards::{back_row, build_inline_keyboard, build_settings_keyboard},
    view_helpers::{clip, escape_html},
};
use crate::{
    core::ports::user_prompts::PromptAction, interfaces::shared::localization::LANG_DISPLAY,
};
use serde_json::{json, Value};

pub const EFFORT_VALUES: [&str; 6] = ["", "low", "medium", "high", "xhigh", "max"];
pub fn _fmt_temp(value: &Value, b: &TelegramBridge) -> String {
    value
        .as_f64()
        .map(|n| format!("{n:.2}"))
        .unwrap_or_else(|| b.t("params.default_provider"))
}
pub fn _fmt_effort(value: &str, b: &TelegramBridge) -> String {
    let effort = if EFFORT_VALUES[1..].contains(&value) {
        value
    } else {
        "default"
    };
    b.t(&format!("params.effort_{effort}"))
}
pub fn settings_text(b: &TelegramBridge) -> String {
    format!(
        "⚙️ <b>{}</b>\n\n{}",
        escape_html(b.t("tgm.settings_title")),
        escape_html(b.t("tgm.settings_guide"))
    )
}
pub async fn show_language_settings(cb: &Value, b: &TelegramBridge) {
    let l = b.localization();
    let current = l.get_lang();
    let choices = LANG_DISPLAY
        .iter()
        .map(|&(lang, name)| {
            (
                if lang == current {
                    format!("✓ {name}")
                } else {
                    name.into()
                },
                format!("language:{lang}"),
            )
        })
        .collect::<Vec<_>>();
    b.edit_inline_message(
        cb,
        &format!("<b>{}</b>\n\n{}", b.t("lang.title"), b.t("lang.subtitle")),
        build_inline_keyboard(&[choices, back_row("menu:settings", &l)]),
    )
    .await
}
pub async fn show_silent_settings(cb: &Value, b: &TelegramBridge) {
    let (status, toggle) = if b.silent_mode() {
        ("tgm.silent_enabled", "tgm.silent_disable_btn")
    } else {
        ("tgm.silent_disabled", "tgm.silent_enable_btn")
    };
    let mut tools = b.t("tgm.silent_tools_btn");
    let mut answer = b.t("tgm.silent_answer_btn");
    if b.silent_tool_dump() {
        tools.insert_str(0, "✓ ")
    } else {
        answer.insert_str(0, "✓ ")
    }
    let rows = vec![
        vec![(b.t(toggle), "silent:toggle".into())],
        vec![
            (tools, "silent:tools".into()),
            (answer, "silent:answer".into()),
        ],
        back_row("menu:settings", &b.localization()),
    ];
    b.edit_inline_message(
        cb,
        &format!(
            "<b>{}</b>\n\n{}",
            b.t(status),
            b.t("tgm.silent_description")
        ),
        build_inline_keyboard(&rows),
    )
    .await
}
pub async fn _send_role_text(name: &str, text: &str, b: &TelegramBridge) -> MenuResult {
    if text.encode_utf16().count() <= MESSAGE_LIMIT {
        b.send_immediate(
            &format!("<pre>{}</pre>", escape_html(text)),
            Value::Null,
            false,
        )
        .await?;
        return Ok(());
    }
    if let Err(error) = b
        .send_document(text.as_bytes().into(), &format!("{name}.txt"), None, None)
        .await
    {
        b.record(
            "warning",
            "telegram.prompt_file.send_failed",
            "Не удалось отправить файл промпта в Telegram",
            json!({"exception":error}),
        );
        b.say(&escape_html(b.t("tgm.prompt_file_send_failed")))
            .await;
    }
    Ok(())
}
pub fn _role_preview(text: &str, b: &TelegramBridge) -> String {
    if text.is_empty() {
        format!("<i>{}</i>", b.t("tgm.role_empty"))
    } else {
        format!("<blockquote>{}</blockquote>", escape_html(clip(text, 350)))
    }
}
impl TelegramMenu {
    pub async fn show_settings(&self, cb: &Value) -> MenuResult {
        self.state.data.lock().settings_actions = Default::default();
        self.bridge
            .edit_inline_message(
                cb,
                &settings_text(&self.bridge),
                build_settings_keyboard(self.bridge.silent_mode(), &self.l()),
            )
            .await;
        Ok(())
    }
    pub async fn show_params(&self, cb: Option<&Value>) -> MenuResult {
        let token_value = self
            .get("max_tokens")
            .as_i64()
            .filter(|v| *v != 0)
            .map(|v| v.to_string())
            .unwrap_or_else(|| self.t("params.default_provider"));
        let effort = _fmt_effort(
            self.get("reasoning_effort").as_str().unwrap_or_default(),
            &self.bridge,
        );
        let mut rows = vec![];
        for (key, value) in [
            ("effort", effort),
            ("temp", _fmt_temp(&self.get("temperature"), &self.bridge)),
            ("tokens", token_value),
        ] {
            rows.push(vec![(
                clip(
                    &format!("{}: {value}", self.t(&format!("tgm.par_{key}"))),
                    BUTTON_LABEL_LIMIT,
                ),
                format!("par:{key}"),
            )])
        }
        let mut modes = vec![];
        for mode in ["pro", "fast"] {
            let status = if self.flag(mode, false) { "on" } else { "off" };
            modes.push((
                format!(
                    "⚡ {}: {}",
                    self.t(&format!("params.{mode}")),
                    self.t(&format!("params.{mode}_{status}"))
                ),
                format!("par:{mode}"),
            ))
        }
        rows.push(modes);
        rows.push(self.back("menu:settings"));
        self.show(
            cb,
            &format!(
                "🎚 <b>{}</b>\n\n{}",
                self.t("tgm.params_title"),
                escape_html(self.t("tgm.params_guide"))
            ),
            &rows,
        )
        .await
    }
    pub async fn show_effort(&self, cb: &Value) -> MenuResult {
        let current = self.get("reasoning_effort");
        let current = current.as_str().unwrap_or_default();
        let mut rows = vec![];
        for value in EFFORT_VALUES {
            let marker = if value == current { "✅" } else { "🧠" };
            rows.push(vec![(
                format!(
                    "{marker} {}",
                    clip(&_fmt_effort(value, &self.bridge), BUTTON_LABEL_LIMIT - 2)
                ),
                format!("pareff:{}", if value.is_empty() { "-" } else { value }),
            )])
        }
        rows.push(self.back("menu:params"));
        self.show(
            Some(cb),
            &format!(
                "<b>{}</b>\n<i>{}</i>",
                self.t("tgm.par_effort"),
                self.tr(
                    "tgm.current",
                    json!({"value":_fmt_effort(current,&self.bridge)})
                )
            ),
            &rows,
        )
        .await
    }
    pub async fn set_effort(&self, cb: &Value, value: &str) -> MenuResult {
        if !EFFORT_VALUES.contains(&value) {
            self.bridge
                .answer_callback(cb, &self.t("tgm.unknown_effort"), true)
                .await;
            return Ok(());
        }
        self.set("reasoning_effort", value)?;
        self.bridge
            .answer_callback(
                cb,
                &self.tr(
                    "tgm.saved",
                    json!({"setting":"effort","value":_fmt_effort(value,&self.bridge)}),
                ),
                false,
            )
            .await;
        self.show_params(Some(cb)).await
    }
    pub async fn _set_param(&self, parameter: &str, raw: &str) -> MenuResult<bool> {
        let normalized = raw.trim().to_lowercase();
        let reset = matches!(normalized.as_str(), "" | "off" | "-" | "x" | "none");
        let value = match parameter {
            "temperature" if reset => Ok(Value::Null),
            "max_tokens" if reset => Ok(json!(0)),
            "temperature" => match normalized.replace(',', ".").parse::<f64>() {
                Ok(value) if (0.0..=2.0).contains(&value) => Ok(json!(value)),
                Ok(_) => Err("params.out_of_range_temp"),
                Err(_) => Err("params.invalid_number"),
            },
            "max_tokens" => match normalized.parse::<i64>() {
                Ok(value) if (0..=200000).contains(&value) => Ok(json!(value)),
                Ok(_) => Err("params.out_of_range_max"),
                Err(_) => Err("params.invalid_int"),
            },
            _ => return Err(format!("Unknown generation parameter: {parameter}")),
        };
        match value {
            Ok(v) => self.set(parameter, v)?,
            Err(key) => {
                self.bridge.say(&escape_html(self.t(key))).await;
                return Ok(false);
            }
        }
        self.show_params(None).await?;
        Ok(true)
    }
    pub async fn flow_param_input(&self, cb: &Value, parameter: &str) -> MenuResult {
        let hint = self.t(if parameter == "temperature" {
            "tgm.temp_hint"
        } else {
            "tgm.tokens_hint"
        });
        loop {
            let Some(raw) = self
                .ask(&format!("🎚 <b>{parameter}</b>\n{hint}"), Default::default())
                .await?
            else {
                return self.show_params(Some(cb)).await;
            };
            if self._set_param(parameter, &raw).await? {
                return Ok(());
            }
        }
    }
    pub async fn show_role(&self, cb: Option<&Value>) -> MenuResult {
        let prompts = self.user_prompts.list_user_prompts()?;
        let active = self.user_prompts.get_active_user_prompt()?;
        let (toggle, state) = if self.flag("user_prompt_enabled", true) {
            ("tgm.role_turn_off", "tgm.on")
        } else {
            ("tgm.role_turn_on", "tgm.off")
        };
        let mut rows = vec![vec![(
            format!("{} ({})", self.t(toggle), self.t(state)),
            "role:toggle".into(),
        )]];
        for (index, prompt) in prompts.iter().enumerate() {
            let marker = if active.as_ref().is_some_and(|p| p.name == prompt.name) {
                "✅"
            } else {
                "🎭"
            };
            rows.push(vec![(
                format!("{marker} {}", clip(&prompt.name, BUTTON_LABEL_LIMIT - 2)),
                format!("role:view:{index}"),
            )])
        }
        rows.push(vec![(self.t("tgm.role_create_btn"), "role:create".into())]);
        rows.push(self.back("menu:settings"));
        self.show(
            cb,
            &format!(
                "🎭 <b>{}</b>\n<i>{}</i>\n\n{}",
                self.t("tgm.role_title"),
                self.tr("tgm.role_count", json!({"n":prompts.len()})),
                escape_html(self.t("tgm.role_guide"))
            ),
            &rows,
        )
        .await
    }
    pub async fn show_role_prompt(&self, cb: Option<&Value>, index: usize) -> MenuResult {
        let prompts = self.user_prompts.list_user_prompts()?;
        let Some(prompt) = prompts.get(index) else {
            return self.show_role(cb).await;
        };
        let mut rows = vec![];
        if self
            .user_prompts
            .get_active_user_prompt()?
            .is_none_or(|p| p.name != prompt.name)
        {
            rows.push(vec![(
                self.t("tgm.role_select_btn"),
                format!("role:select:{index}"),
            )])
        }
        for action in ["edit", "delete"] {
            rows.push(vec![(
                self.t(&format!("tgm.role_{action}_btn")),
                format!("role:{action}:{index}"),
            )])
        }
        rows.push(self.back("menu:role"));
        self.show(
            cb,
            &format!(
                "🎭 <b>{}</b>\n{}",
                escape_html(&prompt.name),
                _role_preview(&prompt.text, &self.bridge)
            ),
            &rows,
        )
        .await
    }
    pub async fn toggle_role(&self, cb: &Value) -> MenuResult {
        self.set(
            "user_prompt_enabled",
            !self.flag("user_prompt_enabled", true),
        )?;
        self.show_role(Some(cb)).await
    }
    pub async fn select_role_prompt(&self, cb: &Value, index: usize) -> MenuResult {
        if let Some(prompt) = self.user_prompts.list_user_prompts()?.get(index) {
            if !self
                .user_prompts
                .apply_if_unchanged(prompt, PromptAction::Select)?
            {
                return self.stale(cb).await;
            }
        }
        self.show_role(Some(cb)).await
    }
    pub async fn edit_role_flow(&self, cb: Option<&Value>, index: usize) -> MenuResult {
        let prompts = self.user_prompts.list_user_prompts()?;
        let Some(prompt) = prompts.get(index) else {
            return self.show_role(cb).await;
        };
        if !prompt.text.is_empty() {
            _send_role_text(&prompt.name, &prompt.text, &self.bridge).await?
        }
        let raw = self
            .ask(
                &format!(
                    "🎭 <b>{}</b>\n{}",
                    escape_html(&prompt.name),
                    self.t("tgm.role_edit_hint")
                ),
                AskOptions {
                    accept_text_file: true,
                    ..Default::default()
                },
            )
            .await?;
        let Some(raw) = raw.filter(|s| !s.trim().is_empty()) else {
            return self.show_role_prompt(cb, index).await;
        };
        if !self
            .user_prompts
            .apply_if_unchanged(prompt, PromptAction::Update(&raw))?
        {
            self.bridge
                .say(&escape_html(self.t("prompt.changed")))
                .await;
            return self.show_role(None).await;
        }
        // While waiting for input, another prompt may have shifted the list.
        let current = self.user_prompts.list_user_prompts()?;
        match current.iter().position(|saved| saved.name == prompt.name) {
            Some(current_index) => self.show_role_prompt(None, current_index).await,
            None => self.show_role(None).await,
        }
    }
    pub async fn create_role_flow(&self, cb: &Value) -> MenuResult {
        let name = self
            .ask(
                &format!(
                    "<b>{}</b>\n{}",
                    self.t("tgm.role_create_btn"),
                    self.t("tgm.role_name_hint")
                ),
                Default::default(),
            )
            .await?;
        let Some(name) = name.filter(|s| !s.trim().is_empty()) else {
            return self.show_role(Some(cb)).await;
        };
        let Ok(prompt) = self.user_prompts.create_user_prompt(name.trim(), "") else {
            self.bridge
                .say(&escape_html(self.t("tgm.role_name_invalid")))
                .await;
            return self.show_role(None).await;
        };
        let index = self
            .user_prompts
            .list_user_prompts()?
            .iter()
            .position(|saved| saved.name == prompt.name)
            .ok_or("Missing saved prompt")?;
        self.edit_role_flow(None, index).await
    }
}
