use super::{
    super::{
        base::{map, normalize_proxy_url},
        config::number,
        provider_plugins::{Unsubscribe, UsageListener},
        registry::ProviderRegistry,
    },
    auth::{_account_id, ChatGPTAuth, DEFAULT_AUTH},
};
use crate::core::{
    model_mapper::truthy,
    models::{
        primitives::JsonMap, provider_definitions::ApiProviderDefinition,
        providers::LimitResetOutcome, usage::int_value,
    },
};
use chrono::{DateTime, NaiveDate, NaiveDateTime, Utc};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    sync::{Arc, LazyLock},
    time::{Duration, Instant},
};

pub const CHATGPT_USAGE_URL: &str = "https://chatgpt.com/backend-api/wham/usage";
const CACHE_TTL: u64 = 30;

fn used_percent(window: &Value) -> Option<f64> {
    number(&window["used_percent"])
        .filter(|value| value.is_finite())
        .map(|value| value.clamp(0., 100.))
}

pub fn parse_chatgpt_weekly_usage(data: &Value) -> Option<JsonMap> {
    let rate = data.get("rate_limit")?;
    let mut weekly: Option<(i64, f64, &Value)> = None;
    let mut five_hour_remaining = None;
    let mut five_hour_reset_after_seconds = None;
    for name in ["primary_window", "secondary_window"] {
        let window = &rate[name];
        let seconds = if truthy(&window["limit_window_seconds"]) {
            let Some(v) = int_value(&window["limit_window_seconds"]) else {
                continue;
            };
            v
        } else {
            0
        };
        let Some(used) = used_percent(window) else {
            continue;
        };
        if seconds == 18000 {
            five_hour_remaining = Some(100. - used);
            five_hour_reset_after_seconds = _reset_after_seconds(window);
        }
        if seconds >= 6 * 24 * 60 * 60 && weekly.is_none_or(|(previous, _, _)| previous < seconds) {
            weekly = Some((seconds, used, window));
        }
    }
    let secondary = &rate["secondary_window"];
    if weekly.is_none() && !truthy(&secondary["limit_window_seconds"]) {
        weekly = used_percent(secondary).map(|used| (0, used, secondary));
    }
    let Some((seconds, used, window)) = weekly else {
        return five_hour_remaining.map(|p|map(json!({"five_hour_remaining_percent":p,"five_hour_reset_after_seconds":five_hour_reset_after_seconds})));
    };
    Some(map(json!({
        "five_hour_remaining_percent":five_hour_remaining,
        "five_hour_reset_after_seconds":five_hour_reset_after_seconds,
        "used_percent":used,"remaining_percent":100.-used,
        "reset_after_seconds":_reset_after_seconds(window),
        "reset_at":window["reset_at"],"window_seconds":seconds,"plan_type":data["plan_type"]
    })))
}
pub fn _reset_after_seconds(window: &Value) -> Option<i64> {
    if let Some(value) = number(&window["reset_after_seconds"]).filter(|n| n.is_finite()) {
        return Some(value.ceil().max(0.) as i64);
    }
    let input = window["reset_at"].as_str()?;
    let datetime = DateTime::parse_from_rfc3339(input)
        .ok()
        .map(|t| t.with_timezone(&Utc))
        .or_else(|| {
            [
                "%Y-%m-%dT%H:%M:%S%.f",
                "%Y-%m-%d %H:%M:%S%.f",
                "%Y-%m-%dT%H:%M",
                "%Y-%m-%d %H:%M",
            ]
            .iter()
            .find_map(|fmt| {
                NaiveDateTime::parse_from_str(input, fmt)
                    .ok()
                    .map(|t| t.and_utc())
            })
        })
        .or_else(|| {
            NaiveDate::parse_from_str(input, "%Y-%m-%d")
                .ok()?
                .and_hms_opt(0, 0, 0)
                .map(|t| t.and_utc())
        })?;
    let duration = datetime - Utc::now();
    Some((duration.num_seconds() + i64::from(duration.subsec_nanos() > 0)).max(0))
}

pub trait ChatGPTDefinitionSource: Send + Sync {
    fn get_definitions(&self) -> IndexMap<String, ApiProviderDefinition>;
}
impl ChatGPTDefinitionSource for ProviderRegistry {
    fn get_definitions(&self) -> IndexMap<String, ApiProviderDefinition> {
        ProviderRegistry::get_definitions(self)
    }
}
type CredentialTag = [u8; 32];

fn tag(token: &str, account: &str) -> CredentialTag {
    let mut digest = Sha256::new();
    digest.update((token.len() as u64).to_le_bytes());
    digest.update(token.as_bytes());
    digest.update(account.as_bytes());
    digest.finalize().into()
}

#[derive(Clone)]
struct CachedUsage {
    fetched: Instant,
    credential: Option<CredentialTag>,
    values: JsonMap,
}

pub struct ChatGPTUsage {
    pub auth: Arc<ChatGPTAuth>,
    pub url: String,
    pub clock: Arc<dyn Fn() -> Instant + Send + Sync>,
    snapshots: Mutex<HashMap<String, CachedUsage>>,
    refresh_lock: tokio::sync::Mutex<()>,
    listeners: Arc<Mutex<HashMap<String, Vec<UsageListener>>>>,
}
impl ChatGPTUsage {
    pub fn new(auth: Arc<ChatGPTAuth>) -> Self {
        Self {
            auth,
            url: CHATGPT_USAGE_URL.into(),
            clock: Arc::new(Instant::now),
            snapshots: Default::default(),
            refresh_lock: Default::default(),
            listeners: Default::default(),
        }
    }
    fn credential_tag(&self, id: &str) -> Option<CredentialTag> {
        let auth = self.auth.load_chatgpt_auth(id).ok()??;
        let token = auth
            .get("access_token")?
            .as_str()
            .filter(|s| !s.is_empty())?;
        let account = auth
            .get("account_id")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty());
        Some(tag(
            token,
            &account
                .map(str::to_owned)
                .unwrap_or_else(|| _account_id(&[token])),
        ))
    }

    fn cached(&self, id: &str, ttl: Option<u64>, current: bool, display: bool) -> Option<JsonMap> {
        let CachedUsage {
            fetched,
            credential,
            mut values,
        } = self.snapshots.lock().get(id).cloned()?;
        if current && (credential.is_none() || credential != self.credential_tag(id)) {
            return None;
        }
        let elapsed = (self.clock)().saturating_duration_since(fetched).as_secs();
        if ttl.is_some_and(|s| elapsed >= s) {
            return None;
        }
        for (percentage, field) in [
            (
                "five_hour_remaining_percent",
                "five_hour_reset_after_seconds",
            ),
            ("remaining_percent", "reset_after_seconds"),
        ] {
            let seconds = values.get(field).and_then(Value::as_i64);
            let remaining = seconds.map(|n| n.saturating_sub(elapsed as i64).max(0));
            let expired = remaining.map_or(elapsed >= CACHE_TTL, |n| n == 0);
            if display && expired {
                values.shift_remove(percentage);
                values.shift_remove(field);
            } else if let Some(remaining) = remaining {
                values.insert(field.into(), remaining.into());
            }
        }
        Some(values)
    }
    pub fn get_cached_chatgpt_usage(&self, id: &str) -> Option<JsonMap> {
        self.cached(id, None, false, false)
    }

    /// Cached percentages are displayable only for the credential that fetched
    /// them and never after the corresponding rate-limit window has reset.
    pub fn get_current_chatgpt_usage(&self, id: &str) -> Option<JsonMap> {
        self.cached(id, None, true, true)
    }
    pub fn clear_chatgpt_usage_cache(&self, id: &str) {
        self.snapshots.lock().remove(id);
    }
    pub fn subscribe_chatgpt_usage(&self, id: &str, listener: UsageListener) -> Unsubscribe {
        let listeners = self.listeners.clone();
        let id = id.to_owned();
        {
            let mut registry = listeners.lock();
            let bucket = registry.entry(id.clone()).or_default();
            if !bucket.iter().any(|other| Arc::ptr_eq(other, &listener)) {
                bucket.push(listener.clone());
            }
        }
        Arc::new(move || {
            if let Some(bucket) = listeners.lock().get_mut(&id) {
                bucket.retain(|other| !Arc::ptr_eq(other, &listener));
            }
        })
    }
    fn notify(&self, id: &str, snapshot: &JsonMap) {
        let listeners = self.listeners.lock().get(id).cloned().unwrap_or_default();
        for listener in listeners {
            if std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| listener(snapshot.clone())))
                .is_err()
            {
                log::debug!("ChatGPT usage listener failed");
            }
        }
    }
    async fn request(
        &self,
        id: &str,
        proxy: &str,
        path: &str,
        body: Option<Value>,
    ) -> Result<(CredentialTag, Value), String> {
        let url = reqwest::Url::parse(&self.url)
            .and_then(|url| url.join(path))
            .map_err(|e| e.to_string())?;
        let proxy = normalize_proxy_url(proxy)?;
        let mut builder = reqwest::Client::builder()
            .no_proxy()
            .connect_timeout(Duration::from_secs(5))
            .timeout(Duration::from_secs(10))
            .redirect(reqwest::redirect::Policy::none());
        if !proxy.is_empty() {
            builder = builder.proxy(reqwest::Proxy::all(&proxy).map_err(|e| e.to_string())?);
        }
        let client = builder.build().map_err(|e| e.to_string())?;
        let mut refresh = false;
        loop {
            let (token, account) = self
                .auth
                .get_chatgpt_access(id, refresh, &proxy)
                .await
                .map_err(|e| e.to_string())?;
            let credential = tag(&token, &account);
            let mut request = match &body {
                Some(body) => client.post(url.clone()).json(body),
                None => client.get(url.clone()),
            }
            .bearer_auth(token)
            .header("Accept", "application/json")
            .header("Originator", "necli")
            .header("User-Agent", "necli/1.0");
            if !account.is_empty() {
                request = request.header("ChatGPT-Account-Id", account);
            }
            let response = request.send().await.map_err(|e| e.to_string())?;
            if !refresh && response.status() == 401 {
                refresh = true;
                continue;
            }
            if !response.status().is_success() {
                return Err(format!("HTTP {}", response.status()));
            }
            let data = response.json::<Value>().await.map_err(|e| e.to_string())?;
            return Ok((credential, data));
        }
    }

    pub(in super::super) async fn available_resets(
        &self,
        id: &str,
        proxy: &str,
    ) -> Result<u64, String> {
        let (_, data) = self
            .request(id, proxy, "rate-limit-reset-credits", None)
            .await?;
        data["available_count"]
            .as_u64()
            .ok_or_else(|| "Invalid reset credit count".into())
    }

    pub(in super::super) async fn reset_limits(
        &self,
        id: &str,
        proxy: &str,
    ) -> Result<LimitResetOutcome, String> {
        let body = json!({"redeem_request_id": uuid::Uuid::new_v4()});
        let (_, data) = self
            .request(id, proxy, "rate-limit-reset-credits/consume", Some(body))
            .await?;
        let outcome = LimitResetOutcome::deserialize(&data["code"]).map_err(|e| e.to_string())?;
        if outcome == LimitResetOutcome::Reset {
            let _lock = self.refresh_lock.lock().await;
            self.clear_chatgpt_usage_cache(id);
            self.fetch_usage(id, proxy).await;
        }
        Ok(outcome)
    }

    pub async fn refresh_chatgpt_usage(
        &self,
        id: &str,
        force: bool,
        proxy: &str,
    ) -> Option<JsonMap> {
        if !force {
            if let Some(snapshot) = self.cached(id, Some(CACHE_TTL), true, false) {
                return Some(snapshot);
            }
        }
        let _lock = self.refresh_lock.lock().await;
        if let Some(snapshot) =
            self.cached(id, Some(if force { 2 } else { CACHE_TTL }), true, false)
        {
            return Some(snapshot);
        }
        self.fetch_usage(id, proxy).await;
        self.cached(id, None, true, false)
    }

    async fn fetch_usage(&self, id: &str, proxy: &str) {
        match self.request(id, proxy, "", None).await {
            Ok((credential, data)) if self.credential_tag(id) == Some(credential) => {
                if let Some(snapshot) = parse_chatgpt_weekly_usage(&data) {
                    self.store_snapshot(id, snapshot, Some(credential));
                }
            }
            Ok(_) => (),
            Err(e) => log::debug!("ChatGPT usage refresh failed: {e}"),
        }
    }
    pub fn cache_snapshot(&self, id: &str, snapshot: JsonMap) {
        self.store_snapshot(id, snapshot, self.credential_tag(id));
    }

    fn store_snapshot(&self, id: &str, values: JsonMap, credential: Option<CredentialTag>) {
        self.snapshots.lock().insert(
            id.into(),
            CachedUsage {
                fetched: (self.clock)(),
                credential,
                values: values.clone(),
            },
        );
        self.notify(id, &values);
    }
    pub fn schedule_chatgpt_usage_refresh(self: &Arc<Self>, id: &str, force: bool, proxy: &str) {
        let (this, id, proxy) = (self.clone(), id.to_owned(), proxy.to_owned());
        tokio::spawn(async move {
            this.refresh_chatgpt_usage(&id, force, &proxy).await;
        });
    }
    pub async fn refresh_connected_chatgpt_usage(
        &self,
        registry: &dyn ChatGPTDefinitionSource,
        force: bool,
    ) -> Option<JsonMap> {
        let mut result = None;
        for definition in registry.get_definitions().into_values() {
            if definition.r#type == "chatgpt"
                && self
                    .auth
                    .chatgpt_auth_status(&definition.id)
                    .get("authenticated")
                    .is_some_and(truthy)
            {
                result = self
                    .refresh_chatgpt_usage(&definition.id, force, &definition.proxy)
                    .await;
            }
        }
        result
    }
}
pub static DEFAULT_USAGE: LazyLock<Arc<ChatGPTUsage>> =
    LazyLock::new(|| Arc::new(ChatGPTUsage::new(DEFAULT_AUTH.clone())));
pub fn get_cached_chatgpt_usage(id: &str) -> Option<JsonMap> {
    DEFAULT_USAGE.get_cached_chatgpt_usage(id)
}
pub fn clear_chatgpt_usage_cache(id: &str) {
    DEFAULT_USAGE.clear_chatgpt_usage_cache(id)
}
pub fn subscribe_chatgpt_usage(id: &str, listener: UsageListener) -> Unsubscribe {
    DEFAULT_USAGE.subscribe_chatgpt_usage(id, listener)
}
pub async fn refresh_chatgpt_usage(id: &str, force: bool, proxy: &str) -> Option<JsonMap> {
    DEFAULT_USAGE.refresh_chatgpt_usage(id, force, proxy).await
}
pub fn schedule_chatgpt_usage_refresh(id: &str, force: bool, proxy: &str) {
    DEFAULT_USAGE.schedule_chatgpt_usage_refresh(id, force, proxy)
}
pub async fn refresh_connected_chatgpt_usage(
    registry: &dyn ChatGPTDefinitionSource,
    force: bool,
) -> Option<JsonMap> {
    DEFAULT_USAGE
        .refresh_connected_chatgpt_usage(registry, force)
        .await
}
pub fn schedule_connected_chatgpt_usage_refresh(
    registry: Arc<dyn ChatGPTDefinitionSource>,
    force: bool,
) {
    tokio::spawn(async move {
        refresh_connected_chatgpt_usage(registry.as_ref(), force).await;
    });
}
