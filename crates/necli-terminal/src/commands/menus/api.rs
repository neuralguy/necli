//! API provider catalog, credentials, model metadata and discovery.
use super::{
    super::definitions::contracts::{CommandUi, MenuItem, SlashResult, TextValidator},
    _style::{confirm_delete, confirm_reset, facts_line},
};
use crate::{
    application::{frontend::runtime::FrontendRuntimeService, providers::service::ProviderService},
    core::{
        model_mapper::truthy,
        models::{
            constants::DEFAULT_CONTEXT_LIMIT,
            primitives::JsonMap,
            providers::{
                LimitResetOutcome, ModelConfigurationView, ProviderCommand, ProviderTemplate,
                ProviderView, UsageSnapshot,
            },
        },
        ports::settings::SettingsPort,
    },
    interfaces::{
        cli::ui::provider_usage::format_provider_usage, shared::localization::Localization,
    },
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{collections::BTreeSet, sync::Arc};
use unicode_width::UnicodeWidthStr;

type Result<T = ()> = std::result::Result<T, String>;

#[derive(Clone)]
pub struct ProviderMenu {
    pub providers: Arc<ProviderService>,
    pub runtime: Arc<FrontendRuntimeService>,
    pub settings: Arc<dyn SettingsPort>,
    pub ui: Arc<dyn CommandUi>,
}

impl ProviderMenu {
    pub fn new(
        providers: Arc<ProviderService>,
        runtime: Arc<FrontendRuntimeService>,
        settings: Arc<dyn SettingsPort>,
        ui: Arc<dyn CommandUi>,
    ) -> Self {
        Self {
            providers,
            runtime,
            settings,
            ui,
        }
    }
    pub(super) fn tr(&self, key: &str, values: Value) -> String {
        Localization::new(&*self.settings)
            .t(key, values.as_object().unwrap_or(&Default::default()))
            .unwrap_or_else(|_| key.into())
    }
    pub(super) fn t(&self, key: &str) -> String {
        self.tr(key, Value::Null)
    }
    pub(super) fn setting(&self, key: &str, fallback: &str) -> String {
        self.settings
            .get(key, fallback.into())
            .as_str()
            .unwrap_or(fallback)
            .into()
    }
    pub(super) fn facts(&self, parts: &[&str]) -> String {
        facts_line(parts, &*self.settings)
    }
    pub(super) fn execute(&self, id: &str, action: &str, values: Value) -> Result<Value> {
        self.providers.execute(ProviderCommand {
            provider_id: id.into(),
            action: action.into(),
            values: values.as_object().cloned().unwrap_or_default(),
        })
    }
    pub(super) fn item(&self, key: &str, hint: &str, value: impl Into<String>) -> MenuItem {
        MenuItem {
            label: self.t(key),
            hint: if hint.is_empty() {
                String::new()
            } else {
                self.t(hint)
            },
            value: value.into(),
        }
    }
    pub(super) async fn choose(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        cursor: usize,
    ) -> Option<usize> {
        let details = CardDetails {
            facts: if subtitle.is_empty() {
                vec![]
            } else {
                vec![subtitle.clone()]
            },
            ..Default::default()
        };
        self.choose_card(title, subtitle, items, cursor, details)
            .await
    }
    pub(super) async fn choose_card(
        &self,
        title: String,
        subtitle: String,
        items: Vec<MenuItem>,
        cursor: usize,
        details: CardDetails,
    ) -> Option<usize> {
        let count = items.len();
        self.ui
            .detailed_card(
                title,
                subtitle,
                items,
                cursor.min(count.saturating_sub(1)),
                details,
            )
            .await
            .filter(|i| *i < count)
    }
    pub(super) async fn confirm(&self, question: String) -> bool {
        confirm_delete(question, &*self.settings, &*self.ui).await
    }
    async fn info(&self, key: &str, text: String, ok: bool) {
        let items = if ok {
            vec![MenuItem::label(self.t("common.ok"))]
        } else {
            vec![]
        };
        self.ui.choose(self.t(key), text, items, 0, false).await;
    }
    fn format_template(&self, family: &str) -> Result<ProviderTemplate> {
        self.providers
            .templates()
            .into_iter()
            .find(|tpl| !tpl.format_label_key.is_empty() && tpl.api_format == family)
            .ok_or_else(|| format!("Unknown provider format: {family}"))
    }
    pub fn _catalog_sizing_items(&self, rows: &[ProviderRow]) -> (String, [String; 4]) {
        let label = rows
            .iter()
            .map(|r| &r.label)
            .max_by_key(|s| s.width())
            .cloned()
            .unwrap_or_default();
        let mut columns = self.column_headers();
        for row in rows {
            for (col, content) in columns.iter_mut().zip(row.columns()) {
                if content.width() > col.width() {
                    *col = content.to_owned()
                }
            }
        }
        (label, columns)
    }
    fn column_headers(&self) -> [String; 4] {
        [
            "api.field_base_url",
            "api.col_keys",
            "api.col_models",
            "api.col_balance",
        ]
        .map(|k| self.t(k))
    }
    fn catalog_items(&self, rows: &[ProviderRow]) -> Vec<MenuItem> {
        let mut items = rows
            .iter()
            .map(|row| MenuItem {
                label: row.label.clone(),
                value: row.hint.clone(),
                hint: row.columns()[1..].join("  "),
            })
            .collect::<Vec<_>>();
        items.push(MenuItem::separator());
        items.push(self.item("api.add_provider", "api.add_hint", ""));
        items.push(self.item("api.chatgpt_connect", "api.chatgpt_connect_hint", ""));
        items
    }
}

pub(super) fn field<'a>(values: &'a JsonMap, name: &str) -> &'a str {
    values.get(name).and_then(Value::as_str).unwrap_or_default()
}
fn number(values: &JsonMap, name: &str) -> f64 {
    values
        .get(name)
        .and_then(|v| v.as_f64().or_else(|| v.as_str()?.parse().ok()))
        .unwrap_or(0.0)
}
/// Format rate limits and router times to six significant digits.
pub(super) fn general(value: f64) -> String {
    if value == 0. || !value.is_finite() {
        return value.to_string();
    }
    let rendered = format!("{value:.5e}");
    let (head, exp) = rendered.split_once('e').unwrap();
    let e = exp.parse::<i32>().unwrap();
    if !(-4..6).contains(&e) {
        return format!(
            "{}e{e:+03}",
            head.trim_end_matches('0').trim_end_matches('.')
        );
    }
    let fixed = format!("{:.*}", (5 - e) as usize, value);
    if fixed.contains('.') {
        fixed.trim_end_matches('0').trim_end_matches('.').to_owned()
    } else {
        fixed
    }
}
pub fn _ctx_short(n: i64) -> String {
    if n >= 1_000_000 {
        format!("{}M", n / 1_000_000)
    } else {
        format!("{}K", n.div_euclid(1_000))
    }
}
pub fn _validate_int(raw: &str, menu: &ProviderMenu) -> Option<String> {
    (!raw.is_empty() && raw.trim().parse::<i64>().is_err()).then(|| menu.t("params.invalid_int"))
}
pub fn _validate_float(raw: &str, menu: &ProviderMenu) -> Option<String> {
    (!raw.is_empty() && raw.trim().parse::<f64>().is_err()).then(|| menu.t("params.invalid_number"))
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ProviderRow {
    pub label: String,
    pub hint: String,
    pub keys: String,
    pub models: String,
    pub balance: String,
}
impl ProviderRow {
    pub fn columns(&self) -> [&str; 4] {
        [&self.hint, &self.keys, &self.models, &self.balance]
    }
}
fn usage_label(usage: &JsonMap, reporting: bool, default: &str) -> String {
    if reporting {
        return format_provider_usage(Some(usage)).unwrap_or_else(|_| default.into());
    }
    if usage.get("balance").is_some_and(truthy) {
        return format!("{:.2}$", number(usage, "balance"));
    }
    default.into()
}
pub fn _provider_rows(providers: &[ProviderView], menu: &ProviderMenu) -> Vec<ProviderRow> {
    providers
        .iter()
        .map(|p| {
            let id = &p.descriptor.id;
            let usage = menu.providers.usage(id);
            ProviderRow {
                label: p.descriptor.name.clone(),
                hint: p.base_url.clone(),
                keys: menu.providers.credentials(id).len().to_string(),
                models: if p.models.is_empty() {
                    "—".into()
                } else {
                    p.models.len().to_string()
                },
                balance: usage_label(
                    &usage.values,
                    p.descriptor.capabilities.usage_reporting,
                    "—",
                ),
            }
        })
        .collect()
}
#[derive(Default)]
struct Subscriptions(Vec<Arc<dyn Fn() + Send + Sync>>);
impl Drop for Subscriptions {
    fn drop(&mut self) {
        for unsubscribe in self.0.drain(..) {
            unsubscribe()
        }
    }
}

use crate::interfaces::cli::ui::overlays::{CardDecoration, CardDetails, ProviderColumns};

pub async fn _provider_menu(
    providers: &[ProviderView],
    active_api: &str,
    current: Option<isize>,
    menu: &ProviderMenu,
) -> Option<isize> {
    let rows = Arc::new(Mutex::new(_provider_rows(providers, menu)));
    let n = providers.len();
    // The separator occupies a visible row but is never a valid choice.
    let cursor = match current {
        Some(-1) => n + 2,
        Some(i) if i == n as isize => n + 1,
        Some(i) => i.max(0) as usize,
        None => providers
            .iter()
            .position(|p| p.descriptor.id == active_api)
            .unwrap_or(0),
    };
    let mut subscriptions = Subscriptions::default();
    for (index, provider) in providers.iter().enumerate() {
        if provider.descriptor.capabilities.usage_reporting && provider.authenticated {
            let id = &provider.descriptor.id;
            let shared = rows.clone();
            let owner = menu.clone();
            let update = Arc::new(move |usage: UsageSnapshot| {
                let items = {
                    let mut rows = shared.lock();
                    rows[index].balance = usage_label(&usage.values, true, "—");
                    owner.catalog_items(&rows)
                };
                owner.ui.replace_choices(items);
            });
            subscriptions
                .0
                .push(menu.providers.subscribe_usage(id, update));
            menu.providers.schedule_usage_refresh(id, false);
        }
    }
    let items = menu.catalog_items(&rows.lock());
    let headers = menu.column_headers();
    let presentation = ProviderColumns {
        headers: headers.clone(),
        values: Arc::new(move || {
            rows.lock()
                .iter()
                .map(|row| row.columns().map(str::to_owned))
                .collect()
        }),
        active: providers.iter().position(|p| p.descriptor.id == active_api),
    };
    let result = menu
        .ui
        .provider_catalog(
            menu.t("api.title"),
            headers.join("  "),
            items,
            cursor,
            presentation,
        )
        .await;
    drop(subscriptions);
    match result {
        Some(i) if i < n => Some(i as isize),
        Some(i) if i == n + 1 => Some(n as isize),
        Some(i) if i == n + 2 => Some(-1),
        _ => None,
    }
}

pub async fn api_interactive(menu: &ProviderMenu) -> Result<SlashResult> {
    let mut cursor = None;
    loop {
        let active = menu.setting("active_api", "");
        let providers = menu
            .providers
            .list_providers()
            .into_iter()
            .filter(|p| p.descriptor.id != "routers")
            .collect::<Vec<_>>();
        let Some(choice) = _provider_menu(&providers, &active, cursor, menu).await else {
            return Ok(Default::default());
        };
        cursor = Some(choice);
        if choice == -1 {
            _connect_oauth_provider(menu).await?;
            continue;
        }
        if choice == providers.len() as isize {
            _api_add_menu(menu).await?;
            menu.execute("", "reload", json!({}))?;
            continue;
        }
        let id = &providers[choice as usize].descriptor.id;
        if let Some(result) = _api_provider_detail(id, &active, menu).await? {
            return Ok(result);
        }
    }
}
pub async fn _api_model_add(id: &str, menu: &ProviderMenu) -> Result {
    let Some(model_id) = menu
        .ui
        .ask_text(format!("{}:", menu.t("api.field_model_id")), None)
        .await
        .filter(|s| !s.is_empty())
    else {
        return Ok(());
    };
    edit_model_fields(id, &model_id, None, menu).await
}
pub async fn _api_model_edit(
    id: &str,
    model: &ModelConfigurationView,
    menu: &ProviderMenu,
) -> Result {
    edit_model_fields(id, &model.model_id, Some(model), menu).await
}
async fn edit_model_fields(
    id: &str,
    model_id: &str,
    model: Option<&ModelConfigurationView>,
    menu: &ProviderMenu,
) -> Result {
    let head = model
        .map(|m| {
            format!(
                "{}{}",
                m.display_name,
                menu.setting("symbols.separator", " · ")
            )
        })
        .unwrap_or_default();
    let field = |key: &str| format!("{head}{}:", menu.t(key));
    let Some(display_name) = menu
        .ui
        .ask_text_default(
            field("api.field_display_name"),
            model.map(|m| m.display_name.clone()).unwrap_or_default(),
            None,
        )
        .await
    else {
        return Ok(());
    };
    let validate = |int: bool| -> TextValidator {
        let owner = menu.clone();
        Arc::new(move |raw| {
            if int {
                _validate_int(raw, &owner)
            } else {
                _validate_float(raw, &owner)
            }
        })
    };
    let ctx = model
        .map_or(DEFAULT_CONTEXT_LIMIT, |m| m.context_window)
        .to_string();
    let Some(ctx) = menu
        .ui
        .ask_text_default(field("api.field_context_window"), ctx, Some(validate(true)))
        .await
    else {
        return Ok(());
    };
    let mut prices = vec![];
    for (key, initial) in [
        ("api.field_input_price", model.map(|m| m.input_price)),
        ("api.field_output_price", model.map(|m| m.output_price)),
    ] {
        let Some(text) = menu
            .ui
            .ask_text_default(
                field(key),
                initial
                    .map(|v| format!("{v:?}"))
                    .unwrap_or_else(|| "0".into()),
                Some(validate(false)),
            )
            .await
        else {
            return Ok(());
        };
        prices.push(
            text.trim()
                .parse::<f64>()
                .map_err(|_| menu.t("params.invalid_number"))?,
        );
    }
    let context_window = ctx
        .trim()
        .parse::<i64>()
        .map_err(|_| menu.t("params.invalid_int"))?;
    let name = if display_name.is_empty() {
        model.map(|m| m.display_name.as_str()).unwrap_or(model_id)
    } else {
        &display_name
    };
    menu.execute(id,"model_add",json!({"model_id":model_id,"display_name":name,"context_window":context_window,"input_price":prices[0],"output_price":prices[1]}))?;
    Ok(())
}
pub async fn _api_format_choice(current: &str, menu: &ProviderMenu) -> Option<String> {
    let templates = menu
        .providers
        .templates()
        .into_iter()
        .filter(|t| !t.format_label_key.is_empty())
        .collect::<Vec<_>>();
    let selected = templates
        .iter()
        .position(|t| t.api_format == current)
        .unwrap_or_default();
    let items = templates
        .iter()
        .map(|t| menu.item(&t.format_label_key, &t.format_hint_key, ""))
        .collect();
    let choice = menu
        .choose(menu.t("api.select_type"), String::new(), items, selected)
        .await?;
    Some(templates[choice].api_format.clone())
}
pub async fn _confirm_provider_url(
    base: &str,
    suggested: &str,
    menu: &ProviderMenu,
) -> Option<String> {
    let mut items = vec![menu.item("api.keep_url", "", base)];
    if !suggested.is_empty() && suggested != base {
        items.push(menu.item("api.use_default_url", "", suggested));
    }
    let choice = menu
        .choose(
            menu.t("api.type_switch_title"),
            menu.t("api.type_switch_url_warn"),
            items,
            0,
        )
        .await?;
    Some(if choice == 1 { suggested } else { base }.into())
}
fn url_label(menu: &ProviderMenu, head: &str, suggested: &str) -> String {
    let label = menu.t("api.field_base_url");
    if suggested.is_empty() {
        format!("{head}{label}:")
    } else {
        format!("{head}{label} ({suggested}):")
    }
}
pub async fn _api_provider_edit(id: &str, menu: &ProviderMenu) -> Result {
    let Some(view) = menu.providers.get_provider(id) else {
        return Ok(());
    };
    let head = format!(
        "{}{}",
        view.descriptor.name,
        menu.setting("symbols.separator", " · ")
    );
    let Some(name) = menu
        .ui
        .ask_text_default(
            format!("{head}{}:", menu.t("api.field_name")),
            view.descriptor.name.clone(),
            None,
        )
        .await
    else {
        return Ok(());
    };
    let current = view
        .configuration
        .get("api_format")
        .and_then(Value::as_str)
        .unwrap_or("openai");
    let Some(family) = _api_format_choice(current, menu).await else {
        return Ok(());
    };
    let template = menu.format_template(&family)?;
    let Some(mut base) = menu
        .ui
        .ask_text_default(
            url_label(menu, &head, &template.base_url),
            view.base_url.clone(),
            None,
        )
        .await
    else {
        return Ok(());
    };
    if base.is_empty() {
        base = view.base_url.clone()
    }
    if current != family {
        let Some(confirmed) = _confirm_provider_url(&base, &template.base_url, menu).await else {
            return Ok(());
        };
        base = confirmed;
    }
    let mut values = view.configuration;
    values.remove("id");
    values.insert(
        "name".into(),
        if name.is_empty() {
            view.descriptor.name
        } else {
            name
        }
        .into(),
    );
    values.insert(
        "base_url".into(),
        if base.is_empty() { view.base_url } else { base }.into(),
    );
    values.insert("provider_type".into(), template.provider_type.into());
    values.insert("api_format".into(), family.into());
    menu.providers.update_provider(ProviderCommand {
        provider_id: id.to_owned(),
        values,
        ..Default::default()
    })?;
    _refresh_active_api_session(id, &menu.setting("active_api", ""), menu);
    Ok(())
}
pub fn _mask_api_key(key: &str, menu: &ProviderMenu) -> String {
    let count = key.chars().count();
    if count <= 10 {
        return menu.setting("symbols.password", "•").repeat(count);
    }
    format!(
        "{}{}{}",
        key.chars().take(6).collect::<String>(),
        menu.setting("symbols.ellipsis", "…"),
        key.chars().skip(count - 4).collect::<String>()
    )
}
pub fn _key_badge(item: &JsonMap, menu: &ProviderMenu) -> String {
    let balance = number(item, "balance");
    let mut parts = vec![if balance == 0. {
        menu.t("api.key_no_balance")
    } else {
        format!("{balance:.2}$")
    }];
    let rpm = number(item, "rpm");
    if rpm != 0. {
        parts.push(format!("{} rpm", general(rpm)))
    }
    let proxy = field(item, "proxy");
    if !proxy.is_empty() {
        parts.push(proxy.into())
    }
    parts.join(&menu.setting("symbols.separator", " · "))
}
pub fn _refresh_active_api_session(pid: &str, active: &str, menu: &ProviderMenu) {
    if pid == active {
        menu.runtime.invalidate_model()
    }
}

pub async fn _api_keys_menu(id: &str, active: &str, menu: &ProviderMenu) -> Result {
    let mut cursor = 0;
    loop {
        let credentials = menu.providers.credentials(id);
        let mut items = vec![];
        for item in &credentials {
            let key = _mask_api_key(field(item, "key"), menu);
            let name = field(item, "name");
            let icon = if item.get("main").is_some_and(truthy) {
                menu.setting("menu_icons.favorite", "★")
            } else {
                " ".into()
            };
            let (label, hint) = if name.is_empty() {
                (key.as_str(), "")
            } else {
                (name, key.as_str())
            };
            items.push(MenuItem {
                label: format!("{icon} {label}"),
                hint: String::new(),
                value: menu.facts(&[hint, &_key_badge(item, menu)]),
            });
        }
        items.push(menu.item("api.add_key", "api.add_key_hint", ""));
        let Some(choice) = menu
            .choose(
                menu.tr("api.keys_title", json!({"name":id})),
                menu.tr("api.keys_count", json!({"n":credentials.len()})),
                items,
                cursor,
            )
            .await
        else {
            return Ok(());
        };
        cursor = choice;
        if choice == credentials.len() {
            let Some(key) = menu
                .ui
                .ask_secret(format!("{}:", menu.t("api.field_api_key")))
                .await
                .filter(|s| !s.is_empty())
            else {
                continue;
            };
            let Some(name) = menu
                .ui
                .ask_text(menu.t("api.key_name_optional"), None)
                .await
            else {
                continue;
            };
            let Some(proxy) = menu
                .ui
                .ask_text(menu.t("api.key_proxy_optional"), None)
                .await
            else {
                continue;
            };
            menu.execute(
                id,
                "credential_add",
                json!({"api_key":key,"proxy":proxy,"name":name}),
            )?;
            _refresh_active_api_session(id, active, menu);
            continue;
        }
        let current = &credentials[choice];
        let rpm = number(current, "rpm");
        let fallback = |name: &str, label: &str| {
            let text = field(current, name);
            if text.is_empty() {
                menu.t(label)
            } else {
                text.to_owned()
            }
        };
        let name_hint = fallback("name", "api.key_no_name");
        let proxy_hint = fallback("proxy", "api.key_no_proxy");
        let rpm_hint = if rpm != 0. {
            format!("{} RPM", general(rpm))
        } else {
            menu.t("api.key_no_limit")
        };
        let badge = _key_badge(current, menu);
        let actions = vec![
            menu.item("api.key_rename", "", name_hint.clone()),
            menu.item("api.key_change_proxy", "", proxy_hint.clone()),
            menu.item("api.key_make_primary", "api.key_primary_hint", ""),
            menu.item("api.key_balance", "", badge.clone()),
            menu.item("api.key_rpm", "", rpm_hint),
            menu.item("api.key_show", "api.key_show_hint", ""),
            menu.item("api.key_delete", "api.key_delete_hint", ""),
        ];
        let status = if current.get("main").is_some_and(truthy) {
            menu.t("api.key_primary")
        } else {
            String::new()
        };
        let key = field(current, "key");
        let masked = _mask_api_key(key, menu);
        let title = if field(current, "name").is_empty() {
            masked.clone()
        } else {
            name_hint.clone()
        };
        let Some(action) = menu
            .choose(title, menu.facts(&[&status, &masked, &badge]), actions, 0)
            .await
        else {
            continue;
        };
        let refresh = match action {
            0 | 1 => {
                let (field, prompt, current) = if action == 0 {
                    ("name", "api.key_rename_prompt", name_hint)
                } else {
                    ("proxy", "api.key_proxy_prompt", proxy_hint)
                };
                let Some(value) = menu
                    .ui
                    .ask_text(menu.tr(prompt, json!({"current":current})), None)
                    .await
                    .filter(|s| !s.is_empty())
                else {
                    continue;
                };
                let val = if value == "-" { String::new() } else { value };
                menu.execute(id, "credential_update", json!({"index":choice,(field):val}))?;
                action == 1
            }
            2 => {
                menu.execute(id, "credential_main", json!({"index":choice}))?;
                true
            }
            3 | 4 => {
                let prompt = if action == 3 {
                    menu.tr("api.key_balance_prompt", json!({"current":badge}))
                } else if rpm != 0. {
                    menu.tr(
                        "api.key_rpm_current_prompt",
                        json!({"current":general(rpm)}),
                    )
                } else {
                    menu.t("api.key_rpm_prompt")
                };
                let Some(raw) = menu
                    .ui
                    .ask_text(prompt, None)
                    .await
                    .filter(|s| !s.is_empty())
                else {
                    continue;
                };
                let field = if action == 3 { "balance" } else { "rpm" };
                let clear = if action == 3 { "." } else { "-" };
                let value = if raw == clear {
                    0.
                } else {
                    let Ok(n) = raw.trim().replace(',', ".").parse::<f64>() else {
                        continue;
                    };
                    n
                };
                if action == 4 && value < 0. {
                    continue;
                }
                menu.execute(
                    id,
                    "credential_update",
                    json!({"index":choice,(field):value}),
                )?;
                action == 4
            }
            5 => {
                // Only the explicit reveal action displays a full key. Do not
                // append it to a transcript or status notification.
                menu.choose(
                    menu.t("api.key_title"),
                    key.into(),
                    vec![MenuItem::label(menu.t("api.key_back"))],
                    0,
                )
                .await;
                false
            }
            6 => {
                if !menu
                    .confirm(menu.tr("api.key_delete_q", json!({"key_value":masked})))
                    .await
                {
                    continue;
                }
                menu.execute(id, "credential_remove", json!({"index":choice}))?;
                true
            }
            _ => false,
        };
        if refresh {
            _refresh_active_api_session(id, active, menu);
        }
    }
}
fn add_limit_reset(menu: &ProviderMenu, items: &mut Vec<MenuItem>, count: &Result<u64>) -> String {
    match count {
        Ok(0) => menu.tr("api.reset_count", json!({"n":0})),
        Ok(n) => {
            let value = menu.tr("api.reset_count", json!({"n":n}));
            items.push(menu.item("api.reset_limits", "", value));
            String::new()
        }
        Err(_) => menu.t("api.reset_count_failed"),
    }
}

pub async fn _api_provider_detail(
    pid: &str,
    active_api: &str,
    menu: &ProviderMenu,
) -> Result<Option<SlashResult>> {
    let service = &menu.providers;
    let mut cursor = 0;
    let mut resets = None;
    loop {
        let Some(provider) = service.get_provider(pid) else {
            return Ok(None);
        };
        let active = pid == active_api;
        let credentials = service.credentials(pid);
        let caps = &provider.descriptor.capabilities;
        let oauth = caps.auth_kind == "oauth";
        let auth = service.get_auth_flow(pid);
        let has_key = auth.authenticated || !credentials.is_empty();
        let cache = provider.prompt_cache && caps.prompt_cache.value() != "none";
        let streaming = provider.streaming;
        let cache_status = menu.t(if cache {
            "api.prompt_cache_on"
        } else {
            "api.prompt_cache_off"
        });
        let stream_status = menu.t(if streaming {
            "api.streaming_on"
        } else {
            "api.streaming_off"
        });
        let key_status = if oauth {
            if has_key {
                auth.details
                    .get("email")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(str::to_string)
                    .unwrap_or_else(|| menu.t("api.chatgpt_connected"))
            } else {
                menu.t("api.chatgpt_not_connected")
            }
        } else if has_key {
            menu.tr("api.credential_count", json!({"n":credentials.len()}))
        } else {
            format!("API key: {}", menu.t("common.not_set"))
        };
        let balance = usage_label(
            &service.usage(pid).values,
            caps.usage_reporting,
            &menu.t("api.key_no_balance"),
        );
        let model = if provider.default_model.is_empty() {
            provider
                .models
                .first()
                .map(|m| m.model_id.as_str())
                .unwrap_or_default()
        } else {
            &provider.default_model
        };
        let hint = if model.is_empty() {
            menu.t("api.status_no_models")
        } else {
            format!("{}: {model}", menu.t("menu.col_model").to_lowercase())
        };
        let status = if active {
            format!(
                "{} {}",
                menu.setting("menu_icons.enabled", "✓"),
                menu.t("common.active")
            )
        } else {
            menu.t("common.inactive")
        };
        let use_action = menu.item(
            if active {
                "api.switch_model"
            } else {
                "api.use"
            },
            "",
            hint,
        );
        let models_action = menu.item("api.manage_models", "", provider.models.len().to_string());
        let refresh = menu.item("api.refresh_models", "api.refresh_hint", "");
        let stream = menu.item("api.streaming", "", stream_status);
        let mut actions = if oauth {
            let proxy = menu.t(if provider.configuration.get("proxy").is_some_and(truthy) {
                "api.chatgpt_proxy_custom"
            } else {
                "api.chatgpt_proxy_global"
            });
            vec![
                use_action,
                models_action,
                refresh,
                stream,
                MenuItem {
                    label: menu.t("api.chatgpt_disconnect"),
                    hint: key_status.clone(),
                    value: String::new(),
                },
                menu.item("api.chatgpt_proxy", "", proxy),
                menu.item("api.chatgpt_relogin", "api.chatgpt_connect_hint", ""),
            ]
        } else {
            vec![
                use_action,
                menu.item("api.manage_keys", "", key_status.clone()),
                menu.item("api.edit_provider", "api.edit_provider_hint", ""),
                models_action,
                menu.item("api.prompt_cache", "", cache_status),
                stream,
                refresh,
                menu.item("api.delete", "api.delete_permanent", ""),
            ]
        };
        let can_reset = oauth && auth.authenticated;
        let reset_status = if can_reset {
            resets
                .as_ref()
                .map(|count| add_limit_reset(menu, &mut actions, count))
                .unwrap_or_default()
        } else {
            String::new()
        };
        let facts = menu.facts(&[
            &status,
            &provider.base_url,
            if oauth { &key_status } else { "" },
            &balance,
            &reset_status,
        ]);
        let cache_role = if cache { "success" } else { "muted" };
        let streaming_role = if streaming { "success" } else { "muted" };
        let key_role = if has_key { "success" } else { "warning" };
        let design = |icon, icon_role, label_role, badge_role| CardDecoration {
            icon: menu.setting(&format!("menu_icons.{icon}"), ""),
            icon_role,
            label_role,
            badge_role,
        };
        let activation = design("enabled", "success", "success", "");
        let model_icon = design("models", "info", "", "");
        let refresh = design("refresh", "info", "", "");
        let stream = design("limits", streaming_role, "", streaming_role);
        let delete = design("delete", "error", "error", "");
        let details = CardDetails {
            center_selection: false,
            status,
            status_role: if active { "success" } else { "muted" },
            facts: vec![
                provider.base_url.clone(),
                if oauth {
                    menu.facts(&[&key_status, &balance, &reset_status])
                } else {
                    balance
                },
            ],
            decorations: if oauth {
                vec![
                    activation,
                    model_icon,
                    refresh,
                    stream,
                    delete,
                    design("edit", "accent", "", ""),
                    design("refresh", "info", "", ""),
                    design("refresh", "info", "", "accent"),
                ]
            } else {
                vec![
                    activation,
                    design("router", key_role, "", ""),
                    design("edit", "accent", "", ""),
                    model_icon,
                    design("provider", cache_role, "", cache_role),
                    stream,
                    refresh,
                    delete,
                ]
            },
        };
        let title = &provider.descriptor.name;
        let choice = if can_reset && resets.is_none() {
            let mut card = menu.ui.detailed_card(
                title.clone(),
                facts,
                actions.clone(),
                cursor.min(actions.len() - 1),
                details,
            );
            tokio::select! {
                biased;
                choice = &mut card => choice,
                count = service.available_resets(pid) => {
                    let remap = (0..actions.len()).map(Some).collect();
                    let status = add_limit_reset(menu, &mut actions, &count);
                    resets = Some(count);
                    menu.ui.replace_catalog(title.clone(), status, actions, remap);
                    card.await
                }
            }
        } else {
            menu.choose_card(title.clone(), facts, actions, cursor, details)
                .await
        };
        let Some(choice) = choice else {
            return Ok(None);
        };
        cursor = choice;
        match (oauth, choice) {
            (_, 0) => {
                if !has_key
                    && provider
                        .configuration
                        .get("requires_auth")
                        .is_none_or(truthy)
                    || model.is_empty()
                {
                    continue;
                }
                return Ok(Some(SlashResult {
                    switch_api: Some(pid.into()),
                    switch_api_model: Some(model.into()),
                    ..Default::default()
                }));
            }
            (true, 1) | (false, 3) => _api_models_menu(pid, menu).await?,
            (true, 2) | (false, 6) => api_sync_models(Some(pid), menu).await?,
            (true, 3) | (false, 5) => {
                if service.set_streaming(pid, !streaming)? {
                    _refresh_active_api_session(pid, active_api, menu)
                }
            }
            (true, 4) => {
                if !menu.confirm(menu.t("api.chatgpt_disconnect_q")).await {
                    continue;
                }
                service.disconnect(pid)?;
                service.remove_provider(pid)?;
                _refresh_active_api_session(pid, active_api, menu);
                if active {
                    return clear_active(menu);
                }
                return Ok(None);
            }
            (true, 5) => {
                _edit_oauth_proxy(pid, menu).await?;
                resets = None;
            }
            (true, 6) => {
                if oauth_login(menu, Some(pid)).await? {
                    _refresh_active_api_session(pid, active_api, menu);
                    service.schedule_usage_refresh(pid, true);
                    resets = None;
                }
            }
            (true, 7) if can_reset => {
                let Some(Ok(n @ 1..)) = resets else {
                    continue;
                };
                let question = menu.tr("api.reset_limits_q", json!({"account":key_status,"n":n}));
                if !confirm_reset(question, &*menu.settings, &*menu.ui).await {
                    continue;
                }
                let result = {
                    let _spinner = super::_style::with_spinner(&*menu.ui, menu.t("api.resetting"));
                    service.reset_limits(pid).await
                };
                resets = None;
                let message = match result {
                    Ok(LimitResetOutcome::Reset) => "api.reset_done",
                    Ok(LimitResetOutcome::NothingToReset) => "api.reset_unneeded",
                    Ok(LimitResetOutcome::NoCredit) => "api.reset_none",
                    Ok(LimitResetOutcome::AlreadyRedeemed) => "api.reset_used",
                    Err(error) => {
                        menu.info("api.reset_failed", error, true).await;
                        continue;
                    }
                };
                menu.info(message, key_status, true).await;
            }
            (false, 1) => _api_keys_menu(pid, active_api, menu).await?,
            (false, 2) => _api_provider_edit(pid, menu).await?,
            (false, 4) => {
                if service.set_prompt_cache(pid, !cache)? && active {
                    menu.runtime.refresh_active_model().await?;
                }
            }
            (false, 7) => {
                if menu
                    .confirm(menu.tr("api.delete_provider_q", json!({"name":pid})))
                    .await
                {
                    let result = if active { clear_active(menu)? } else { None };
                    menu.execute(pid, "remove", json!({}))?;
                    return Ok(result);
                }
                return Ok(None);
            }
            _ => return Ok(None),
        }
    }
}
fn clear_active(menu: &ProviderMenu) -> Result<Option<SlashResult>> {
    menu.settings.set_values(
        json!({"active_api":"","active_api_model":""})
            .as_object()
            .unwrap()
            .clone(),
    )?;
    Ok(Some(SlashResult {
        switch_api: Some(String::new()),
        ..Default::default()
    }))
}

pub async fn _api_add_menu(menu: &ProviderMenu) -> Result {
    let Some(name) = menu
        .ui
        .ask_text(format!("{}:", menu.t("api.field_name")), None)
        .await
        .filter(|s| !s.is_empty())
    else {
        return Ok(());
    };
    let Some(family) = _api_format_choice("openai", menu).await else {
        return Ok(());
    };
    let template = menu.format_template(&family)?;
    let Some(url) = menu
        .ui
        .ask_text(url_label(menu, "", &template.base_url), None)
        .await
        .filter(|s| !s.is_empty())
    else {
        return Ok(());
    };
    let Some(key) = menu.ui.ask_secret(menu.t("api.add_key_prompt")).await else {
        return Ok(());
    };
    let provider = menu
        .providers
        .create_custom_provider(&name, &template.id, &url, Some(&key))?;
    if provider.descriptor.capabilities.model_discovery {
        let result = {
            let _spinner = super::_style::with_spinner(
                menu.ui.as_ref(),
                menu.tr("api.fetching", json!({"provider":provider.descriptor.name})),
            );
            sync_one(&provider.descriptor.id, false, menu).await
        };
        if let Err(e) = result {
            menu.info("api.add_models_failed", e, true).await;
        }
    }
    Ok(())
}
pub async fn _edit_oauth_proxy(id: &str, menu: &ProviderMenu) -> Result {
    let prompt = menu.t("api.chatgpt_proxy_prompt");
    let mut label = prompt.clone();
    loop {
        let Some(proxy) = menu.ui.ask_secret(label).await else {
            return Ok(());
        };
        match menu.providers.update_provider(ProviderCommand {
            provider_id: id.into(),
            values: json!({"proxy":proxy}).as_object().unwrap().clone(),
            ..Default::default()
        }) {
            Ok(_) => return Ok(()),
            Err(_) => label = format!("{}\n{prompt}", menu.t("proxy.invalid")),
        }
    }
}
pub async fn _connect_oauth_provider(menu: &ProviderMenu) -> Result {
    oauth_login(menu, None).await.map(|_| ())
}

async fn oauth_login(menu: &ProviderMenu, existing: Option<&str>) -> Result<bool> {
    let service = &menu.providers;
    let template = service
        .templates()
        .into_iter()
        .find(|tpl| tpl.capabilities.auth_kind == "oauth")
        .ok_or("No OAuth provider is available")?;
    let id = if let Some(id) = existing {
        id.to_owned()
    } else {
        let mut id = template.id.clone();
        let mut suffix = 2;
        while service.get_provider(&id).is_some() {
            id = format!("{}-{suffix}", template.id);
            suffix += 1;
        }
        menu.execute(
            &id,
            "template_create",
            json!({"template_id":template.id,"name":id}),
        )?;
        id
    };
    let login = tokio::select! {
        biased;
        result = service.authenticate(&id, JsonMap::new()) => Some(result),
        _ = menu.ui.choose(
            menu.t("api.chatgpt_connect"),
            menu.t("api.chatgpt_wait"),
            vec![MenuItem::label(menu.t("api.chatgpt_cancel"))],
            0,
            false,
        ) => None,
    };
    let Some(Ok(auth)) = login else {
        if existing.is_none() {
            service.remove_provider(&id)?;
        }
        if let Some(Err(error)) = login {
            menu.info("api.chatgpt_login_failed", error, true).await;
        }
        return Ok(false);
    };
    let account = auth
        .details
        .get("email")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or(&id);
    service.update_provider(ProviderCommand {
        provider_id: id.clone(),
        values: json!({"name":format!("{} · {account}",template.name)})
            .as_object()
            .unwrap()
            .clone(),
        ..Default::default()
    })?;
    if existing.is_some() {
        return Ok(true);
    }
    menu.ui
        .notice(menu.tr("api.fetching", json!({"provider":template.name})));
    if let Err(e) = sync_one(&id, true, menu).await {
        menu.info("api.refresh_models", e, false).await
    }
    Ok(true)
}
async fn sync_one(provider_id: &str, replace: bool, menu: &ProviderMenu) -> Result<JsonMap> {
    let service = menu.providers.clone();
    let id = provider_id.to_owned();
    tokio::task::spawn_blocking(move || service.sync_models(&id, replace))
        .await
        .map_err(|e| e.to_string())?
}
pub async fn _sync_all_models(replace: bool, menu: &ProviderMenu) -> Vec<String> {
    let mut futures = Vec::new();
    for p in menu
        .providers
        .list_providers()
        .into_iter()
        .filter(|p| p.descriptor.capabilities.model_discovery)
    {
        let service = menu.providers.clone();
        let id = p.descriptor.id;
        futures.push((
            p.descriptor.name,
            tokio::task::spawn_blocking(move || service.sync_models(&id, replace)),
        ));
    }
    let mut outcomes = Vec::new();
    for (name, task) in futures {
        let result = task.await.map_err(|e| e.to_string()).and_then(|v| v);
        outcomes.push(match result {
            Err(error) => format!("{name}: {error}"),
            Ok(values) => {
                let count = |key: &str| {
                    values
                        .get(key)
                        .and_then(Value::as_array)
                        .map_or(0, Vec::len)
                };
                format!(
                    "{name}: +{} / -{} / {}",
                    count("added"),
                    count("removed"),
                    values.get("total").and_then(Value::as_i64).unwrap_or(0)
                )
            }
        });
    }
    outcomes
}
pub async fn api_sync_models(provider_id: Option<&str>, menu: &ProviderMenu) -> Result {
    let choices = vec![
        menu.item("api.refresh_add_only", "api.refresh_add_only_hint", ""),
        menu.item("api.refresh_replace", "api.refresh_replace_hint", ""),
    ];
    let Some(choice) = menu
        .choose(menu.t("api.refresh_models"), String::new(), choices, 0)
        .await
    else {
        return Ok(());
    };
    let replace = choice == 1;
    if let Some(id) = provider_id {
        menu.ui
            .notice(menu.tr("api.fetching", json!({"provider":id})));
        sync_one(id, replace, menu).await?;
    } else {
        menu.ui.notice(menu.t("api.refresh_models"));
        let outcomes = _sync_all_models(replace, menu).await;
        menu.info("api.refresh_models", outcomes.join("\n"), false)
            .await;
    }
    Ok(())
}
fn prices(model: &ModelConfigurationView) -> String {
    format!("${:.2}/${:.2}", model.input_price, model.output_price)
}
pub async fn _api_models_menu(id: &str, menu: &ProviderMenu) -> Result {
    let mut cursor = 0;
    loop {
        let Some(provider) = menu.providers.get_provider(id) else {
            return Ok(());
        };
        let count = provider.models.len();
        let mut items = provider
            .models
            .iter()
            .map(|m| MenuItem {
                label: m.display_name.clone(),
                hint: m.model_id.clone(),
                value: menu.facts(&[&_ctx_short(m.context_window), &prices(m)]),
            })
            .collect::<Vec<_>>();
        items.push(menu.item("api.add_model", "api.add_model_hint", ""));
        items.push(menu.item("api.delete_selected", "api.delete_selected_hint", ""));
        let facts = menu.facts(&[&count.to_string(), &menu.t("menu.model_subtitle")]);
        let mut decorations = vec![CardDecoration::default(); count];
        decorations.extend([
            CardDecoration {
                icon: menu.setting("menu_icons.add", "+"),
                icon_role: "accent",
                label_role: "accent",
                ..Default::default()
            },
            CardDecoration {
                icon: menu.setting("menu_icons.delete", ""),
                icon_role: "error",
                label_role: "error",
                ..Default::default()
            },
        ]);
        let (choice, checked) = menu
            .ui
            .choose_detailed_marked(
                menu.tr("api.models_title", json!({"name":provider.descriptor.name})),
                String::new(),
                items,
                cursor.min(count + 1),
                count,
                BTreeSet::new(),
                CardDetails {
                    center_selection: true,
                    facts: vec![facts],
                    decorations,
                    ..Default::default()
                },
            )
            .await;
        let Some(choice) = choice else { return Ok(()) };
        cursor = choice;
        if choice == count {
            _api_model_add(id, menu).await?;
            continue;
        }
        if choice == count + 1 {
            let indexes = checked
                .into_iter()
                .filter(|i| *i < count)
                .collect::<Vec<_>>();
            if !indexes.is_empty()
                && menu
                    .confirm(menu.tr("api.delete_selected_q", json!({"n":indexes.len()})))
                    .await
            {
                for index in indexes.into_iter().rev() {
                    menu.execute(
                        id,
                        "model_remove",
                        json!({"model_id":provider.models[index].model_id}),
                    )?;
                }
            }
            continue;
        }
        let Some(model) = provider.models.get(choice) else {
            continue;
        };
        let actions = vec![
            menu.item("api.edit", "api.edit_hint", ""),
            menu.item("api.delete", "api.delete_remove", ""),
        ];
        let facts = menu.facts(&[
            &model.model_id,
            &prices(model),
            &_ctx_short(model.context_window),
        ]);
        match menu
            .choose(model.display_name.clone(), facts, actions, 0)
            .await
        {
            Some(0) => _api_model_edit(id, model, menu).await?,
            Some(1)
                if menu
                    .confirm(menu.tr("api.delete_model_q", json!({"name":model.display_name})))
                    .await =>
            {
                menu.execute(id, "model_remove", json!({"model_id":model.model_id}))?;
            }
            _ => {}
        }
    }
}
