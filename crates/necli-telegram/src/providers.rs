use super::{
    commands::{MenuResult, TelegramMenu, TelegramServices},
    constants::{BUTTON_LABEL_LIMIT, PAGINATED_PAGE_SIZE},
    input::{ask_value, input_sequence, AskOptions, InputAction},
    menu_helpers::clamp_page,
    view_helpers::{clip, escape_html},
};
use crate::{
    application::providers::service::ProviderService,
    core::{
        model_mapper::truthy,
        models::providers::{ProviderCommand, ProviderTemplate},
    },
};
use indexmap::IndexMap;
use serde_json::{json, Value};
use unicode_casefold::UnicodeCaseFold;
pub fn _is_unspecified_input(value: &str) -> bool {
    matches!(value, "-" | "")
}
pub fn _template_for_input(raw: &str, providers: &ProviderService) -> Option<ProviderTemplate> {
    let templates = providers.templates();
    for normalized in [false, true] {
        let norm = |s: &str| {
            s.case_fold()
                .filter(|c| !normalized || c.is_alphanumeric())
                .collect::<String>()
        };
        let value = norm(raw.trim());
        for t in templates.iter().filter(|t| !t.format_label_key.is_empty()) {
            if [&t.id, &t.name, &t.provider_type, &t.api_format]
                .iter()
                .any(|label| norm(label) == value)
            {
                return Some(t.clone());
            }
        }
    }
    None
}
pub fn _is_provider_url(value: &str) -> bool {
    !value.chars().any(|c| c.is_whitespace())
        && value.contains("://")
        && url::Url::parse(value).is_ok_and(|url| {
            matches!(url.scheme(), "http" | "https")
                && url.host_str().is_some_and(|s| !s.is_empty())
                && url.query().is_none_or(str::is_empty)
                && url.fragment().is_none_or(str::is_empty)
        })
}
pub fn provider_command(id: &str, action: &str, values: Value) -> ProviderCommand {
    ProviderCommand {
        provider_id: id.into(),
        action: action.into(),
        values: values.as_object().cloned().unwrap_or_default(),
    }
}
pub async fn activate_model_runtime(
    provider_id: &str,
    model_id: &str,
    display_name: &str,
    services: &TelegramServices,
) -> MenuResult {
    services
        .runtime
        .activate_model(provider_id, model_id, display_name)
        .await?;
    services.settings.set_values(
        json!({"active_api":provider_id,"active_api_model":model_id})
            .as_object()
            .unwrap()
            .clone(),
    )
}
impl TelegramMenu {
    pub async fn request_model_switch(
        &self,
        cb: &Value,
        provider_id: &str,
        model_id: &str,
        display_name: &str,
    ) -> bool {
        match activate_model_runtime(provider_id, model_id, display_name, &self.services).await {
            Err(error) => {
                self.bridge.record(
                    "warning",
                    "telegram_model_switch_failed",
                    &error,
                    json!({"exception":error}),
                );
                self.bridge
                    .answer_callback(cb, &format!("{}: {error}", self.t("common.error")), true)
                    .await;
                false
            }
            Ok(()) => {
                self.bridge
                    .answer_callback(
                        cb,
                        &self.tr("tgm.model_chosen", json!({"name":display_name})),
                        false,
                    )
                    .await;
                true
            }
        }
    }
    pub fn arrows(&self, prefix: &str, page: usize, pages: usize) -> Vec<(String, String)> {
        let mut arrows = vec![];
        if page > 0 {
            arrows.push((self.t("tgm.prev"), format!("{prefix}:{}", page - 1)))
        }
        if page + 1 < pages {
            arrows.push((self.t("tgm.next"), format!("{prefix}:{}", page + 1)))
        }
        arrows
    }
    pub async fn show_providers(&self, cb: Option<&Value>, page: i64) -> MenuResult {
        let providers = self
            .services
            .providers
            .list_providers()
            .into_iter()
            .filter(|p| !p.descriptor.capabilities.composite)
            .collect::<Vec<_>>();
        let pages = providers.len().div_ceil(PAGINATED_PAGE_SIZE).max(1);
        let page = clamp_page(page, pages);
        let active = self.get("active_api");
        let buttons = providers
            .iter()
            .skip(page * PAGINATED_PAGE_SIZE)
            .take(PAGINATED_PAGE_SIZE)
            .map(|p| {
                let marker = if active == p.descriptor.id {
                    " ●"
                } else {
                    ""
                };
                (
                    format!(
                        "🛰️ {}{marker}",
                        clip(&p.descriptor.name, BUTTON_LABEL_LIMIT - 3)
                    ),
                    format!("prdsel:{}", p.descriptor.id),
                )
            })
            .collect::<Vec<_>>();
        let mut rows = buttons.chunks(2).map(|r| r.to_vec()).collect::<Vec<_>>();
        let arrows = self.arrows("prv", page, pages);
        if !arrows.is_empty() {
            rows.push(arrows)
        }
        rows.push(vec![(self.t("tgm.add_btn"), "prdadd".into())]);
        rows.push(self.back("menu:settings"));
        let text = format!(
            "🛰 <b>{}</b>\n<i>{} · {}</i>\n\n{}",
            self.t("tgm.providers_title"),
            self.tr("tgm.page", json!({"i":page+1,"n":pages})),
            providers.len(),
            escape_html(self.t("tgm.providers_guide"))
        );
        self.show(cb, &text, &rows).await
    }
    pub async fn show_provider_detail(&self, cb: Option<&Value>, id: &str) -> MenuResult {
        let Some(p) = self.services.providers.get_provider(id) else {
            return self.show_providers(cb, 0).await;
        };
        let active = self.get("active_api") == id;
        let caps = &p.descriptor.capabilities;
        let mut can_activate = !active;
        let mut lines = vec![
            format!(
                "🛰 <b>{}</b> {}",
                escape_html(&p.descriptor.name),
                if active { "●" } else { "" }
            ),
            format!("<code>{}</code>", escape_html(clip(&p.base_url, 60))),
            format!(
                "{}: <code>{}</code> · {}: {}",
                self.t("tgm.provider_type"),
                escape_html(
                    p.configuration
                        .get("type")
                        .and_then(Value::as_str)
                        .unwrap_or_default()
                ),
                self.t("tgm.provider_models"),
                p.models.len()
            ),
        ];
        if caps.auth_kind == "oauth" {
            can_activate &= p.authenticated;
            lines.push(self.t(if p.authenticated {
                "api.chatgpt_connected"
            } else {
                "api.chatgpt_not_connected"
            }))
        }
        let mut rows = vec![];
        if can_activate {
            rows.push(vec![(
                self.t("tgm.pr_activate"),
                format!("prda:{id}:activate"),
            )])
        }
        let mut models = vec![(
            self.tr("tgm.pr_models", json!({"n":p.models.len()})),
            format!("prms:{id}"),
        )];
        if caps.configurable {
            models.insert(
                0,
                (
                    self.tr(
                        "tgm.pr_keys",
                        json!({"n":self.services.providers.credentials(id).len()}),
                    ),
                    format!("prk:{id}"),
                ),
            )
        }
        rows.push(models);
        if caps.auth_kind == "oauth" {
            let proxy = self.t(if p.configuration.get("proxy").is_some_and(truthy) {
                "api.chatgpt_proxy_custom"
            } else {
                "api.chatgpt_proxy_global"
            });
            rows.push(vec![(
                format!("{}: {proxy}", self.t("api.chatgpt_proxy")),
                format!("prda:{id}:proxy"),
            )])
        }
        let status = |value| self.t(if value { "tgm.on" } else { "tgm.off" });
        if caps.configurable {
            rows.push(vec![(self.t("tgm.pr_edit"), format!("prda:{id}:edit"))]);
            rows.push(vec![(
                self.tr("tgm.pr_cache", json!({"state":status(p.prompt_cache)})),
                format!("prda:{id}:cache"),
            )])
        }
        rows.push(vec![(
            self.tr("tgm.pr_streaming", json!({"state":status(p.streaming)})),
            format!("prda:{id}:streaming"),
        )]);
        if caps.configurable {
            rows.push(vec![(self.t("tgm.pr_delete"), format!("prda:{id}:delask"))])
        }
        rows.push(self.back("menu:providers"));
        self.show(cb, &lines.join("\n"), &rows).await
    }
    pub async fn activate_provider(&self, cb: &Value, id: &str) -> MenuResult {
        let Some(p) = self.services.providers.get_provider(id) else {
            return self.stale(cb).await;
        };
        if p.descriptor.capabilities.auth_kind == "oauth" && !p.authenticated {
            self.bridge
                .answer_callback(cb, &self.t("api.chatgpt_not_connected"), true)
                .await;
            return Ok(());
        }
        let model = if p.default_model.is_empty() {
            p.models.first().map_or("", |m| m.model_id.as_str())
        } else {
            p.default_model.as_str()
        };
        if model.is_empty() {
            self.bridge
                .answer_callback(cb, &self.t("tgm.no_models"), true)
                .await;
            return Ok(());
        }
        let display = p
            .models
            .iter()
            .find(|m| m.model_id == model)
            .map_or(model, |m| &m.display_name);
        if self.request_model_switch(cb, id, model, display).await {
            self.show_provider_detail(Some(cb), id).await?
        }
        Ok(())
    }
    pub async fn toggle_prompt_cache(&self, cb: &Value, id: &str) -> MenuResult {
        if let Some(p) = self.services.providers.get_provider(id) {
            self.services.providers.execute(provider_command(
                id,
                "prompt_cache",
                json!({"enabled":!p.prompt_cache}),
            ))?;
        }
        self.show_provider_detail(Some(cb), id).await
    }
    pub async fn toggle_streaming(&self, cb: &Value, id: &str) -> MenuResult {
        if let Some(p) = self.services.providers.get_provider(id) {
            self.services.providers.execute(provider_command(
                id,
                "streaming",
                json!({"enabled":!p.streaming}),
            ))?;
        }
        self.show_provider_detail(Some(cb), id).await
    }
    pub async fn edit_oauth_proxy_flow(&self, cb: &Value, id: &str) -> MenuResult {
        let providers = &self.services.providers;
        if providers
            .get_provider(id)
            .is_none_or(|p| p.descriptor.capabilities.auth_kind != "oauth")
        {
            return self.show_provider_detail(Some(cb), id).await;
        }
        let prompt = self.t("tgm.oauth_proxy_prompt");
        let mut hint = prompt.clone();
        let mut dest = Some(cb);
        loop {
            let Some(mut proxy) = self
                .ask(
                    &escape_html(&hint),
                    AskOptions {
                        inline: true,
                        ..Default::default()
                    },
                )
                .await?
            else {
                break;
            };
            dest = None;
            if proxy.eq_ignore_ascii_case("off") {
                proxy.clear()
            }
            if providers.get_provider(id).is_none() {
                break;
            }
            if providers
                .update_provider(provider_command(id, "update", json!({"proxy":proxy})))
                .is_ok()
            {
                break;
            }
            hint = format!("{}\n{prompt}", self.t("proxy.invalid"))
        }
        self.show_provider_detail(dest, id).await
    }
    pub async fn edit_provider_flow(&self, cb: &Value, id: &str) -> MenuResult {
        let providers = &self.services.providers;
        let Some(p) = providers.get_provider(id) else {
            return self.show_providers(Some(cb), 0).await;
        };
        let prompts = ["tgm.pr_name_hint", "tgm.pr_url_hint", "tgm.pr_type_hint"].map(|key| {
            format!(
                "✏️ <b>{}</b>\n{}",
                escape_html(&p.descriptor.name),
                self.t(key)
            )
        });
        let Some(answers) = input_sequence(&prompts, &self.bridge, &self.state, &self.l()).await?
        else {
            return self.show_provider_detail(Some(cb), id).await;
        };
        let mut values = p.configuration.clone();
        let kind = values.remove("type").unwrap_or_default();
        values.remove("id");
        values.remove("api_key");
        values.insert("provider_type".into(), kind);
        values.insert(
            "name".into(),
            json!(if _is_unspecified_input(&answers[0]) {
                &p.descriptor.name
            } else {
                &answers[0]
            }),
        );
        values.insert(
            "base_url".into(),
            json!(if _is_unspecified_input(&answers[1]) {
                &p.base_url
            } else {
                &answers[1]
            }),
        );
        if !_is_unspecified_input(&answers[2]) {
            let Some(template) = _template_for_input(&answers[2], providers) else {
                self.bridge
                    .say(&escape_html(self.t("api.type_invalid")))
                    .await;
                return self.show_provider_detail(None, id).await;
            };
            if template.changes_format_from(&p.configuration) && _is_unspecified_input(&answers[1])
            {
                self.bridge
                    .say(&escape_html(self.t("api.type_switch_url_warn")))
                    .await;
                return self.show_provider_detail(None, id).await;
            }
            values.insert("provider_type".into(), template.provider_type.into());
            values.insert("api_format".into(), template.api_format.into());
        }
        providers.execute(ProviderCommand {
            provider_id: id.into(),
            values,
            ..Default::default()
        })?;
        self.show_provider_detail(None, id).await
    }
    pub async fn delete_provider_flow(&self, cb: &Value, id: &str) -> MenuResult {
        let hint = format!(
            "<b>{}</b>\n{}:\n<code>{}</code>",
            self.t("tgm.pr_delete"),
            self.t("tgm.pr_delete_hint"),
            escape_html(id)
        );
        let Some(answer) = self.ask(&hint, Default::default()).await? else {
            return self.show_provider_detail(Some(cb), id).await;
        };
        let removal = provider_command(id, "remove", json!({}));
        let error = if answer.trim() != id {
            Some("common.cancel")
        } else if removal
            .deletes_active_provider(self.get("active_api").as_str().unwrap_or_default())
        {
            Some("tgm.pr_delete_active")
        } else {
            None
        };
        if let Some(key) = error {
            self.bridge.say(&escape_html(self.t(key))).await;
            return self.show_provider_detail(None, id).await;
        }
        self.services.providers.execute(removal)?;
        self.bridge
            .say(&escape_html(self.t("tgm.pr_deleted")))
            .await;
        self.show_providers(None, 0).await
    }
    pub async fn add_provider_flow(&self, cb: &Value) -> MenuResult {
        let templates = self
            .services
            .providers
            .templates()
            .into_iter()
            .filter(|t| !t.format_label_key.is_empty())
            .map(|t| (t.id.clone(), t))
            .collect::<IndexMap<_, _>>();
        let choices = templates
            .iter()
            .map(|(id, t)| (id.clone(), format!("🔌 {}", self.t(&t.format_label_key))))
            .collect::<IndexMap<_, _>>();
        let heading = format!("<b>{}</b>", self.t("api.add_title"));
        let mut answers: [String; 4] = Default::default();
        let mut step = 0_i32;
        let mut valid = true;
        while (0..4).contains(&step) {
            let prompt = match step {
                0 => format!("{}:", self.t("api.field_name")),
                1 => format!("{}:", self.t("api.select_type")),
                2 => {
                    let hint = self.t(if templates[&answers[1]].api_format == "anthropic" {
                        "tgm.pr_add_url_anthropic"
                    } else {
                        "tgm.pr_add_url_openai"
                    });
                    if valid {
                        hint
                    } else {
                        format!("{}\n{hint}", self.t("tgm.pr_add_url_invalid"))
                    }
                }
                _ => self.t("tgm.key_send_hint"),
            };
            let opts = AskOptions {
                inline: true,
                optional: step == 3,
                choices: (step == 1).then(|| choices.clone()),
                back_value: Some(InputAction::Back),
                ..Default::default()
            };
            let value = ask_value(
                &format!("{heading}\n{}", escape_html(prompt)),
                &self.bridge,
                &self.state,
                &self.l(),
                opts,
            )
            .await?;
            match value {
                None => break,
                Some(InputAction::Back) => {
                    step -= 1;
                    valid = true
                }
                Some(InputAction::Text(value)) => {
                    if step == 0 && value.is_empty() {
                        continue;
                    }
                    if step == 2 {
                        valid = _is_provider_url(&value);
                        if !valid {
                            continue;
                        }
                    }
                    answers[step as usize] = value;
                    step += 1
                }
            }
        }
        if step != 4 {
            return self.show_providers(Some(cb), 0).await;
        }
        let [name, template, url, mut key] = answers;
        if key == "-" {
            key.clear()
        }
        let providers = self.services.providers.clone();
        let provider = tokio::task::spawn_blocking(move || {
            providers.create_custom_provider(&name, &template, &url, Some(&key))
        })
        .await
        .map_err(|e| e.to_string())??;
        let providers = self.services.providers.clone();
        self.state.spawn(async move {
            tokio::task::spawn_blocking(move || {
                providers.sync_models(&provider.descriptor.id, false)
            })
            .await
            .map_err(|e| e.to_string())?
            .map(|_| ())
        })?;
        self.show_providers(None, 0).await
    }
}
