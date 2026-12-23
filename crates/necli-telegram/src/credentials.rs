use super::{
    commands::{MenuResult, TelegramMenu},
    constants::BUTTON_LABEL_LIMIT,
    input::input_sequence,
    providers::provider_command,
    view_helpers::{clip, escape_html},
};
use crate::core::{model_mapper::truthy, models::primitives::JsonMap};
use serde_json::{json, Value};
pub fn _mask_key(key: &str) -> String {
    let n = key.chars().count();
    if n <= 10 {
        return "•".repeat(n);
    }
    format!(
        "{}…{}",
        key.chars().take(6).collect::<String>(),
        key.chars().skip(n - 4).collect::<String>()
    )
}
fn name(item: &JsonMap) -> String {
    item.get("name")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| _mask_key(item.get("key").and_then(Value::as_str).unwrap_or_default()))
}
fn number(item: &JsonMap, key: &str) -> f64 {
    item.get(key)
        .and_then(|v| v.as_f64().or_else(|| v.as_str()?.parse().ok()))
        .unwrap_or_default()
}
fn clean(value: &str) -> &str {
    if matches!(value, "-" | "off") {
        ""
    } else {
        value
    }
}
impl TelegramMenu {
    pub async fn show_keys(&self, cb: Option<&Value>, id: &str) -> MenuResult {
        let keys = self.services.providers.credentials(id);
        let mut rows = vec![];
        for (index, item) in keys.iter().enumerate() {
            let marker = if item.get("main").is_some_and(truthy) {
                "⭐"
            } else {
                "🔑"
            };
            rows.push(vec![(
                format!("{marker} {}", clip(&name(item), BUTTON_LABEL_LIMIT - 2)),
                format!("prka:{id}:{index}:menu"),
            )]);
        }
        rows.push(vec![(self.t("tgm.key_add"), format!("prkadd:{id}"))]);
        rows.push(self.back(&format!("prdsel:{id}")));
        let text = format!(
            "🔑 <b>{}</b> · {}",
            self.tr("tgm.keys_title", json!({"name":escape_html(id)})),
            keys.len()
        );
        self.show(cb, &text, &rows).await
    }
    pub async fn _show_key_actions(
        &self,
        cb: Option<&Value>,
        id: &str,
        index: usize,
    ) -> MenuResult {
        let keys = self.services.providers.credentials(id);
        let Some(item) = keys.get(index) else {
            return self.show_keys(cb, id).await;
        };
        let key = item.get("key").and_then(Value::as_str).unwrap_or_default();
        let marker = if item.get("main").is_some_and(truthy) {
            " ★"
        } else {
            ""
        };
        let mut text = format!(
            "🔑 <b>{}</b>{marker}\n<code>{}</code>\n{:.2}$ · {} rpm",
            escape_html(name(item)),
            escape_html(_mask_key(key)),
            number(item, "balance"),
            number(item, "rpm")
        );
        if let Some(proxy) = item
            .get("proxy")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
        {
            text.push_str(&format!(" · {}", escape_html(proxy)))
        }
        let button = |key: &str, action: &str| {
            (
                self.t(&format!("tgm.key_{key}")),
                format!("prka:{id}:{index}:{action}"),
            )
        };
        let rows = vec![
            vec![button("make_main", "main")],
            vec![button("rename", "rename"), button("proxy", "proxy")],
            vec![button("balance", "balance"), button("rpm", "rpm")],
            vec![button("show", "show")],
            vec![button("delete", "delete")],
            self.back(&format!("prk:{id}")),
        ];
        self.show(cb, &text, &rows).await
    }
    pub async fn add_key_flow(&self, cb: &Value, id: &str) -> MenuResult {
        let prompts = ["send", "name", "proxy"].map(|kind| {
            format!(
                "<b>{}</b>\n{}",
                self.t("tgm.key_add"),
                self.t(&format!("tgm.key_{kind}_hint"))
            )
        });
        let Some(answers) = input_sequence(&prompts, &self.bridge, &self.state, &self.l()).await?
        else {
            return self.show_keys(Some(cb), id).await;
        };
        if !answers[0].is_empty() {
            self.services.providers.execute(provider_command(
                id,
                "credential_add",
                json!({"api_key":answers[0],"name":clean(&answers[1]),"proxy":clean(&answers[2])}),
            ))?;
        }
        self.show_keys(None, id).await
    }
    pub async fn key_action_flow(
        &self,
        cb: &Value,
        id: &str,
        index: usize,
        action: &str,
    ) -> MenuResult {
        let providers = &self.services.providers;
        if action == "menu" {
            return self._show_key_actions(Some(cb), id, index).await;
        }
        let keys = providers.credentials(id);
        let Some(item) = keys.get(index) else {
            return self.show_keys(Some(cb), id).await;
        };
        let hint = match action {
            "main" => {
                providers.execute(provider_command(
                    id,
                    "credential_main",
                    json!({"index":index}),
                ))?;
                return self._show_key_actions(Some(cb), id, index).await;
            }
            "show" => {
                let key = item.get("key").and_then(Value::as_str).unwrap_or_default();
                return self
                    .show(
                        Some(cb),
                        &format!("<code>{}</code>", escape_html(key)),
                        &vec![self.back(&format!("prka:{id}:{index}:menu"))],
                    )
                    .await;
            }
            "delete" => {
                providers.execute(provider_command(
                    id,
                    "credential_remove",
                    json!({"index":index}),
                ))?;
                self.bridge
                    .answer_callback(cb, &self.t("tgm.key_deleted"), false)
                    .await;
                return self.show_keys(Some(cb), id).await;
            }
            "rename" => "tgm.key_name_hint",
            "proxy" => "tgm.key_proxy_hint",
            "balance" => "tgm.balance_hint",
            "rpm" => "tgm.rpm_hint",
            _ => return self.stale(cb).await,
        };
        let Some(raw) = self
            .ask(&format!("🔑 <b>{}</b>", self.t(hint)), Default::default())
            .await?
        else {
            return self._show_key_actions(Some(cb), id, index).await;
        };
        let value = raw.trim();
        let cancelled = matches!(value.to_lowercase().as_str(), "-" | "off");
        let mut updates = json!({"index":index});
        if matches!(action, "balance" | "rpm") {
            let parsed = if cancelled {
                Ok(0.)
            } else if action == "balance" {
                value.replace(',', ".").parse::<f64>()
            } else {
                value.parse::<f64>()
            };
            let Some(number) = parsed.ok().filter(|v| v.is_finite()) else {
                self.bridge
                    .say(&escape_html(self.t("params.invalid_number")))
                    .await;
                return self._show_key_actions(None, id, index).await;
            };
            updates[action] = json!(number);
        } else {
            updates[if action == "rename" { "name" } else { "proxy" }] =
                json!(if cancelled { "" } else { value });
        }
        providers.execute(provider_command(id, "credential_update", updates))?;
        self._show_key_actions(None, id, index).await
    }
}
