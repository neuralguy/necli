use super::model_catalog::normalize_model_name;
use crate::{
    core::{
        json_parser::loads_file_text,
        model_mapper::{truthy, value_text},
        models::{constants::DEFAULT_CONTEXT_LIMIT, primitives::JsonMap},
    },
    infrastructure::persistence::atomic::{atomic_write_json, lock_file},
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{collections::BTreeSet, fs, path::PathBuf, time::SystemTime};

pub const DEFAULT_ROUND_DELAY_SECONDS: f64 = 2.0;
pub fn _valid_round_delay(v: &Value) -> bool {
    v.as_f64().is_some_and(|n| n.is_finite() && n >= 0.)
}
pub fn normalize_base_url(url: &str) -> String {
    let url = url.trim();
    let (base, tail) = url.split_at(url.find(['?', '#']).unwrap_or(url.len()));
    let mut base = base.trim_end_matches('/');
    let suffix = "/chat/completions";
    if base.to_ascii_lowercase().ends_with(suffix) {
        base = base[..base.len() - suffix.len()].trim_end_matches('/');
    }
    format!("{base}{tail}")
}
pub(crate) use crate::core::json_parser::coerce_json_float as number;
pub fn _parse_balance(v: &Value) -> f64 {
    number(v).unwrap_or_default().max(0.)
}
pub fn _parse_rpm(v: &Value) -> f64 {
    _parse_balance(v)
}
pub(crate) fn string(v: &Value) -> String {
    if truthy(v) {
        value_text(v).trim().to_owned()
    } else {
        String::new()
    }
}
pub fn _parse_api_key_entry(v: &Value) -> Option<Value> {
    let parsed;
    let item = if let Some(s) = v.as_str() {
        let (key, proxy) = s.trim().split_once('|').unwrap_or((s, ""));
        parsed = json!({"key":key.trim(),"proxy":proxy.trim()});
        &parsed
    } else {
        v
    };
    if !item.is_object() {
        return None;
    }
    let key = string(if truthy(&item["key"]) {
        &item["key"]
    } else {
        &item["api_key"]
    });
    if key.is_empty() {
        return None;
    }
    Some(
        json!({"key":key,"proxy":string(&item["proxy"]),"main":truthy(&item["main"]),"name":string(&item["name"]),"balance":_parse_balance(&item["balance"]),"rpm":_parse_rpm(&item["rpm"])}),
    )
}
pub fn _parse_api_key_entries(s: &str) -> Vec<Value> {
    s.split(['\n', ','])
        .filter_map(|s| _parse_api_key_entry(&Value::from(s)))
        .collect()
}
pub fn _normalize_api_credentials(items: &[Value]) -> Vec<Value> {
    let mut main_seen = false;
    let mut records: Vec<_> = items
        .iter()
        .filter_map(_parse_api_key_entry)
        .map(|mut v| {
            let main = truthy(&v["main"]) && !main_seen;
            v["main"] = main.into();
            main_seen |= main;
            v
        })
        .collect();
    if !main_seen {
        if let Some(first) = records.first_mut() {
            first["main"] = true.into();
        }
    }
    records
}
fn round(n: f64, places: usize) -> f64 {
    format!("{n:.places$}").parse().unwrap_or(n)
}
pub fn _compact_credential(v: &Value) -> Value {
    let mut compact = json!({"key":v["key"]});
    for field in ["proxy", "main", "name"] {
        if truthy(&v[field]) {
            compact[field] = v[field].clone();
        }
    }
    for (field, places) in [("balance", 6), ("rpm", 3)] {
        let n = _parse_balance(&v[field]);
        if n != 0. {
            compact[field] = round(n, places).into();
        }
    }
    compact
}
pub fn _normalize_router_route(v: &Value) -> Option<Value> {
    let p = string(&v["provider_id"]);
    let m = string(&v["model_id"]);
    (!p.is_empty() && !m.is_empty() && p != "routers")
        .then(|| json!({"provider_id":p,"model_id":m}))
}
fn list(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn list_mut(v: &mut Value) -> &mut Vec<Value> {
    if !v.is_array() {
        *v = json!([]);
    }
    v.as_array_mut().unwrap()
}
fn replace_or_append(items: &mut Vec<Value>, id: &str, entry: Value) {
    if let Some(record) = items.iter_mut().find(|r| r["id"] == id) {
        *record = entry;
    } else {
        items.push(entry);
    }
}
fn prune_routes(data: &mut Value, provider: &str, removed: impl Fn(&str) -> bool) {
    let Some(routers) = data.get_mut("routers").and_then(Value::as_array_mut) else {
        return;
    };
    let matches = |route: &Value| {
        route["provider_id"].as_str().map(str::trim) == Some(provider)
            && removed(route["model_id"].as_str().unwrap_or_default().trim())
    };
    for router in routers {
        if let Some(routes) = router.get_mut("routes").and_then(Value::as_array_mut) {
            routes.retain(|route| !matches(route));
        }
        if matches(&router["decision_route"]) {
            router["decision_route"] = Value::Null;
        }
    }
}
fn missing_models<'a>(old: &'a Value, models: &[Value]) -> BTreeSet<&'a str> {
    let mut removed: BTreeSet<_> = list(old)
        .iter()
        .filter_map(|model| model["id"].as_str())
        .collect();
    for mid in models.iter().filter_map(|model| model["id"].as_str()) {
        removed.remove(mid);
    }
    removed
}
fn positive_integer(value: &Value) -> bool {
    // Reject non-integers rather than truncating a valid count on a
    // configuration round trip.
    value.as_number().is_some_and(|n| {
        let digits = n.as_str();
        digits != "0" && digits.bytes().all(|c| c.is_ascii_digit())
    })
}
fn router(item: &Value) -> Option<Value> {
    if !item.is_object() {
        return None;
    }
    let id = string(&item["id"]);
    if id.is_empty() {
        return None;
    }
    let name = string(&item["name"]);
    let routes: Vec<_> = list(&item["routes"])
        .iter()
        .filter_map(_normalize_router_route)
        .collect();
    let mode = if item["mode"].is_null() {
        if truthy(&item["parallel"]) {
            json!("parallel")
        } else {
            json!("sequential")
        }
    } else {
        item["mode"].clone()
    };
    let rounds = item
        .get("rounds")
        .filter(|v| positive_integer(v))
        .cloned()
        .unwrap_or_else(|| json!(1));
    let delay = if _valid_round_delay(&item["round_delay_seconds"]) {
        item["round_delay_seconds"].clone()
    } else {
        json!(DEFAULT_ROUND_DELAY_SECONDS)
    };
    Some(
        json!({"id":id,"name":if name.is_empty(){&id}else{&name},"routes":routes,"enabled":item.get("enabled").is_none_or(truthy),"timeout_seconds":item["timeout_seconds"],"rounds":rounds,"round_delay_seconds":delay,"mode":mode,"decision_route":_normalize_router_route(&item["decision_route"]),"routing_hint":item.get("routing_hint").map(value_text).unwrap_or_default()}),
    )
}
type FileState = (u64, Option<SystemTime>, u64);
#[derive(Default)]
struct Cache {
    data: Option<Value>,
    load_failed: bool,
    file_state: Option<FileState>,
}
/// Synchronized, separately cached configuration for exactly one API file.
pub struct ApiConfiguration {
    pub file: PathBuf,
    cache: Mutex<Cache>,
}
impl ApiConfiguration {
    pub fn new(file: impl Into<PathBuf>) -> Self {
        Self {
            file: file.into(),
            cache: Mutex::default(),
        }
    }
    fn file_state(&self) -> std::io::Result<Option<FileState>> {
        let metadata = match fs::metadata(&self.file) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error),
        };
        #[cfg(unix)]
        let ino = std::os::unix::fs::MetadataExt::ino(&metadata);
        #[cfg(not(unix))]
        let ino = 0;
        Ok(Some((ino, metadata.modified().ok(), metadata.len())))
    }
    pub fn reset_apis_cache(&self) {
        let mut cache = self.cache.lock();
        cache.data = None;
        cache.file_state = None;
    }
    fn load_locked(&self, cache: &mut Cache) -> Value {
        let state = match self.file_state() {
            Ok(state) => state,
            Err(error) => {
                // A failed stat is not a missing file. In particular, do not
                // publish an empty writable profile over inaccessible data.
                cache.load_failed = true;
                cache.data = None;
                log::warn!("Failed to inspect APIs config {}: {error}. Saving is disabled until the file is accessible", self.file.display());
                return json!({"providers":[],"keys":{}});
            }
        };
        if state == cache.file_state {
            if let Some(v) = &cache.data {
                return v.clone();
            }
        }
        let mut data = json!({"providers":[],"keys":{}});
        cache.load_failed = false;
        if state.is_some() {
            let read = fs::read_to_string(&self.file)
                .map_err(|e| e.to_string())
                .and_then(|s| loads_file_text(&s))
                .and_then(|v| {
                    if v.is_object() {
                        Ok(v)
                    } else {
                        Err("root must be a JSON object".into())
                    }
                });
            match read {
                Ok(v) => data = v,
                Err(error) => {
                    cache.load_failed = true;
                    log::warn!("Failed to load APIs config {}: {error}. Saving is disabled until the file is fixed",self.file.display());
                }
            }
        }
        if let Some(items) = data.get_mut("providers").and_then(Value::as_array_mut) {
            for provider in items {
                if let Some(models) = provider.get_mut("models").and_then(Value::as_array_mut) {
                    for model in models {
                        let id = string(&model["id"]);
                        let name = string(&model["display_name"]);
                        if !id.is_empty()
                            && (name.is_empty() || name == id)
                            && (model["context_window"].as_f64() == Some(128_000.0)
                                || model["context_window"] == "128000")
                        {
                            model["context_window"] = DEFAULT_CONTEXT_LIMIT.into();
                        }
                    }
                }
            }
        }
        cache.data = Some(data.clone());
        cache.file_state = state;
        data
    }
    pub fn _load_apis(&self) -> Value {
        self.load_locked(&mut self.cache.lock())
    }
    fn save_locked(&self, cache: &mut Cache, data: &Value) -> Result<(), String> {
        if cache.load_failed {
            log::warn!(
                "Refusing to save APIs config after a failed load of {}",
                self.file.display()
            );
            return Ok(());
        }
        atomic_write_json(&self.file, data).map_err(|e| e.to_string())?;
        cache.file_state = self.file_state().map_err(|e| e.to_string())?;
        cache.data = Some(data.clone());
        Ok(())
    }
    pub fn _save_apis(&self, data: &Value) -> Result<(), String> {
        self.save_locked(&mut self.cache.lock(), data)
    }
    // All nested edits operate on this same in-memory snapshot under both locks.
    fn edit<T>(
        &self,
        apply: impl FnOnce(&mut Value) -> Result<Option<T>, String>,
    ) -> Result<Option<T>, String> {
        let mut cache = self.cache.lock();
        let _file_lock = lock_file(self.file.with_extension("lock")).map_err(|e| e.to_string())?;
        let mut data = self.load_locked(&mut cache);
        let result = apply(&mut data)?;
        if result.is_some() {
            self.save_locked(&mut cache, &data)?;
        }
        Ok(result)
    }
    pub fn list_api_configs(&self) -> Vec<Value> {
        list(&self._load_apis()["providers"]).to_vec()
    }
    pub fn list_routers(&self) -> Vec<Value> {
        list(&self._load_apis()["routers"])
            .iter()
            .filter_map(router)
            .collect()
    }
    pub fn get_router(&self, id: &str) -> Option<Value> {
        self.list_routers().into_iter().find(|r| r["id"] == id)
    }
    fn save_route(
        data: &mut Value,
        id: &str,
        name: &str,
        routes: &[Value],
    ) -> Result<Value, String> {
        let id = id.trim();
        let routes: Vec<_> = routes.iter().filter_map(_normalize_router_route).collect();
        if id.is_empty() {
            return Err("Router ID is required".into());
        }
        if routes.is_empty() {
            return Err("Router must contain at least one model".into());
        }
        let routers = list_mut(&mut data["routers"]);
        let mut entry = router(&json!({"id":id,"name":name.trim(),"routes":routes})).unwrap();
        if let Some(old) = routers.iter().filter_map(router).find(|r| r["id"] == id) {
            for k in [
                "enabled",
                "timeout_seconds",
                "rounds",
                "round_delay_seconds",
                "mode",
                "decision_route",
                "routing_hint",
            ] {
                entry[k] = old[k].clone();
            }
        }
        replace_or_append(routers, id, entry.clone());
        Ok(entry)
    }
    pub fn save_router(&self, id: &str, name: &str, routes: &[Value]) -> Result<Value, String> {
        if id.trim().is_empty() {
            return Err("Router ID is required".into());
        }
        if !routes.iter().any(|r| _normalize_router_route(r).is_some()) {
            return Err("Router must contain at least one model".into());
        }
        self.edit(|data| Self::save_route(data, id, name, routes).map(Some))
            .map(Option::unwrap)
    }
    fn update(
        &self,
        key: &str,
        id: &str,
        edit: impl FnOnce(&mut Value) -> bool,
    ) -> Result<bool, String> {
        self.edit(|data| {
            let Some(items) = data.get_mut(key).and_then(Value::as_array_mut) else {
                return Ok(None);
            };
            let Some(record) = items.iter_mut().find(|r| r["id"] == id) else {
                return Ok(None);
            };
            Ok(edit(record).then_some(()))
        })
        .map(|r| r.is_some())
    }
    pub fn set_router_settings(&self, id: &str, values: &JsonMap) -> Result<bool, String> {
        let mut values = values.clone();
        if values.keys().any(|k| {
            !matches!(
                k.as_str(),
                "timeout_seconds"
                    | "rounds"
                    | "round_delay_seconds"
                    | "mode"
                    | "decision_route"
                    | "routing_hint"
            )
        }) {
            return Err("Unknown router setting".into());
        }
        if values.get("timeout_seconds").is_some_and(|v| {
            !v.is_null() && (v.is_string() || !number(v).is_some_and(|n| n.is_finite() && n > 0.))
        }) {
            return Err("Timeout must be a positive finite number of seconds".into());
        }
        if values.get("rounds").is_some_and(|v| !positive_integer(v)) {
            return Err("Round count must be a positive integer".into());
        }
        if values
            .get("round_delay_seconds")
            .is_some_and(|v| !_valid_round_delay(v))
        {
            return Err("Round delay must be a finite non-negative number of seconds".into());
        }
        if values
            .get("mode")
            .is_some_and(|v| !matches!(v.as_str(), Some("sequential" | "parallel" | "automatic")))
        {
            return Err("Unknown router mode".into());
        }
        if let Some(v) = values.get_mut("decision_route").filter(|v| !v.is_null()) {
            *v = _normalize_router_route(v)
                .ok_or("Decision model must be a non-composite provider/model pair")?;
        }
        if let Some(v) = values.get_mut("routing_hint") {
            *v = Value::from(v.as_str().ok_or("routing_hint must be a string")?.trim());
        }
        self.update("routers", id, |entry| {
            let Some(normalized) = router(entry) else {
                return false;
            };
            let map = entry.as_object_mut().unwrap();
            map.shift_remove("parallel");
            for k in ["mode", "decision_route", "routing_hint"] {
                map.insert(k.to_owned(), normalized[k].clone());
            }
            map.extend(values);
            true
        })
    }
    pub fn set_router_enabled(&self, id: &str, enabled: bool) -> Result<bool, String> {
        self.update("routers", id, |r| {
            r["enabled"] = enabled.into();
            true
        })
    }
    fn remove(&self, group: &str, id: &str) -> Result<bool, String> {
        self.edit(|data| {
            let records = list_mut(&mut data[group]);
            let count = records.len();
            records.retain(|r| r["id"] != id);
            if count == records.len() {
                return Ok(None);
            }
            if group == "providers" {
                prune_routes(data, id, |_| true);
                if let Some(keys) = data.get_mut("keys").and_then(Value::as_object_mut) {
                    keys.shift_remove(id);
                }
            }
            Ok(Some(()))
        })
        .map(|v| v.is_some())
    }
    pub fn remove_router(&self, id: &str) -> Result<bool, String> {
        self.remove("routers", id)
    }
    pub fn move_router_route(&self, id: &str, index: i64, offset: i64) -> Result<bool, String> {
        self.edit(|data| {
            let Some(mut item) = list(&data["routers"])
                .iter()
                .filter_map(router)
                .find(|r| r["id"] == id)
            else {
                return Ok(None);
            };
            let name = string(&item["name"]);
            let routes = list_mut(&mut item["routes"]);
            let target = index.saturating_add(offset);
            if index < 0
                || target < 0
                || index as usize >= routes.len()
                || target as usize >= routes.len()
            {
                return Ok(None);
            }
            routes.swap(index as usize, target as usize);
            Self::save_route(data, id, &name, routes).map(Some)
        })
        .map(|v| v.is_some())
    }
    fn route_balances(&self, routers: impl IntoIterator<Item = Value>) -> f64 {
        let mut ids = BTreeSet::new();
        for r in routers {
            for route in list(&r["routes"]) {
                ids.insert(string(&route["provider_id"]));
            }
        }
        ids.iter()
            .map(|id| self.get_provider_balance(id))
            .fold(0.0, |sum, value| sum + value)
    }
    pub fn get_router_balance(&self, id: &str) -> f64 {
        self.route_balances(self.get_router(id))
    }
    /// Additional provider options are passed by name in `options`.
    pub fn add_api_config(
        &self,
        id: &str,
        name: &str,
        base_url: &str,
        options: &JsonMap,
    ) -> Result<Value, String> {
        self.edit(|data|{
            let store=list_mut(&mut data["providers"]);
            let old=store.iter_mut().find(|r|r["id"]==id);
            let mut opts=options.clone();
            let streaming=opts.shift_remove("streaming").filter(|v|!v.is_null()).or_else(||old.as_ref().and_then(|v|v.get("streaming").cloned())).and_then(|v|v.as_bool()).unwrap_or(true);
            let models=opts.shift_remove("models").filter(Value::is_array).unwrap_or_else(||json!([]));
            let api_key=opts.shift_remove("api_key").unwrap_or_default();
            let provider_type=opts.shift_remove("provider_type").unwrap_or_else(||json!("openai_compatible"));
            let api_format=opts.shift_remove("api_format").unwrap_or_else(||json!("openai"));
            let default_model=opts.shift_remove("default_model").unwrap_or_else(||json!(""));
            let mut entry=json!({"id":id,"name":name,"type":provider_type,"base_url":normalize_base_url(base_url),"api_format":api_format,"models":models,"default_model":default_model,"enabled":true,"streaming":streaming});
            entry.as_object_mut().unwrap().extend(opts);
            if let Some(previous) = old {
                let old = std::mem::replace(previous, entry.clone());
                let removed = missing_models(&old["models"], list(&models));
                if !removed.is_empty() {
                    prune_routes(data, id, |mid| removed.contains(mid));
                }
            } else {
                store.push(entry.clone());
            }
            if let Some(key)=api_key.as_str().filter(|s|!s.is_empty()){Self::paste_keys(data,id,key)?;}
            Ok(Some(entry))
        }).map(Option::unwrap)
    }
    pub fn remove_api_config(&self, id: &str) -> Result<bool, String> {
        self.remove("providers", id)
    }
    fn credentials(data: &Value, id: &str) -> Vec<Value> {
        let raw = &data["keys"][id];
        let entries = if raw.is_string() {
            std::slice::from_ref(raw)
        } else {
            list(raw)
        };
        if id == "anthropic" {
            if let Ok(value) = std::env::var("ANTHROPIC_AUTH_TOKEN") {
                let token = value.trim();
                if !token.is_empty() {
                    return vec![
                        json!({"key":token,"proxy":"","main":true,"name":"ANTHROPIC_AUTH_TOKEN"}),
                    ];
                }
            }
        }
        _normalize_api_credentials(entries)
    }
    pub fn get_api_credentials(&self, id: &str) -> Vec<Value> {
        Self::credentials(&self._load_apis(), id)
    }
    fn keys(data: &mut Value) -> Result<&mut JsonMap, String> {
        if data.get("keys").is_none() {
            data["keys"] = json!({});
        }
        data["keys"]
            .as_object_mut()
            .ok_or_else(|| "keys must be a JSON object".into())
    }
    fn edit_credentials(
        &self,
        id: &str,
        edit: impl FnOnce(&mut Vec<Value>) -> Result<(), String>,
    ) -> Result<(), String> {
        self.edit(|data| {
            let mut items = Self::credentials(data, id);
            edit(&mut items)?;
            let entries = _normalize_api_credentials(&items);
            let keys = Self::keys(data)?;
            if entries.is_empty() {
                keys.shift_remove(id);
            } else {
                keys.insert(
                    id.to_owned(),
                    Value::Array(entries.iter().map(_compact_credential).collect()),
                );
            }
            Ok(Some(()))
        })
        .map(|_| ())
    }
    pub fn set_api_credentials(&self, id: &str, credentials: &[Value]) -> Result<(), String> {
        self.edit_credentials(id, |entries| {
            *entries = credentials.to_vec();
            Ok(())
        })
    }
    pub fn add_api_credential(
        &self,
        id: &str,
        key: &str,
        proxy: &str,
        name: &str,
    ) -> Result<(), String> {
        self.edit_credentials(id, |entries| {
            entries.push(json!({"key":key,"proxy":proxy,"name":name}));
            Ok(())
        })
    }
    fn edit_credential(
        &self,
        id: &str,
        index: i64,
        edit: impl FnOnce(&mut Vec<Value>, usize),
    ) -> Result<(), String> {
        self.edit_credentials(id, |entries| {
            if index < 0 || index as usize >= entries.len() {
                return Err("API key index out of range".into());
            }
            edit(entries, index as usize);
            Ok(())
        })
    }
    pub fn update_api_credential_proxy(
        &self,
        id: &str,
        index: i64,
        proxy: &str,
    ) -> Result<(), String> {
        self.edit_credential(id, index, |v, i| v[i]["proxy"] = proxy.trim().into())
    }
    pub fn set_main_api_credential(&self, id: &str, index: i64) -> Result<(), String> {
        self.edit_credential(id, index, |v, i| {
            for (j, entry) in v.iter_mut().enumerate() {
                entry["main"] = (i == j).into()
            }
        })
    }
    pub fn set_api_credential_name(&self, id: &str, index: i64, name: &str) -> Result<(), String> {
        self.edit_credential(id, index, |v, i| v[i]["name"] = name.trim().into())
    }
    pub fn set_api_credential_balance(
        &self,
        id: &str,
        index: i64,
        balance: f64,
    ) -> Result<(), String> {
        self.edit_credential(id, index, |v, i| v[i]["balance"] = balance.into())
    }
    pub fn set_api_credential_rpm(&self, id: &str, index: i64, rpm: f64) -> Result<(), String> {
        self.edit_credential(id, index, |v, i| v[i]["rpm"] = rpm.into())
    }
    pub fn spend_api_credential(
        &self,
        id: &str,
        key: &str,
        amount: f64,
    ) -> Result<Option<f64>, String> {
        if amount <= 0. {
            return Ok(None);
        }
        self.edit(|data| {
            let Some(raw) = data.get_mut("keys").and_then(|keys| keys.get_mut(id)) else {
                return Ok(None);
            };
            if raw.is_string() {
                *raw = Value::Array(vec![raw.take()]);
            }
            let Some(items) = raw.as_array_mut() else {
                return Ok(None);
            };
            for item in items {
                let Some(entry) = _parse_api_key_entry(item).filter(|v| v["key"] == key) else {
                    continue;
                };
                let balance = round(_parse_balance(&entry["balance"]) - amount, 6).max(0.);
                if !item.is_object() {
                    *item = json!({"key":entry["key"]});
                }
                if balance != 0. {
                    item["balance"] = balance.into();
                } else {
                    item.as_object_mut().unwrap().shift_remove("balance");
                }
                return Ok(Some(balance));
            }
            Ok(None)
        })
    }
    pub fn get_provider_balance(&self, id: &str) -> f64 {
        if id == "routers" {
            return self.route_balances(self.list_routers());
        }
        self.get_api_credentials(id)
            .iter()
            .map(|v| _parse_balance(&v["balance"]))
            // Preserve positive zero when there are no credential balances.
            .fold(0.0, |sum, value| sum + value)
    }
    pub fn remove_api_credential(&self, id: &str, index: i64) -> Result<(), String> {
        self.edit_credential(id, index, |v, i| {
            v.remove(i);
        })
    }
    fn paste_keys(data: &mut Value, id: &str, key: &str) -> Result<(), String> {
        let entries = _parse_api_key_entries(key);
        let value = if entries.iter().any(|e| truthy(&e["proxy"])) {
            entries
        } else {
            entries.into_iter().map(|v| v["key"].clone()).collect()
        };
        Self::keys(data)?.insert(id.to_owned(), Value::Array(value));
        Ok(())
    }
    pub fn set_api_key(&self, id: &str, key: &str) -> Result<(), String> {
        self.edit(|data| Self::paste_keys(data, id, key).map(Some))
            .map(|_| ())
    }
    pub fn set_provider_prompt_cache(&self, id: &str, enabled: bool) -> Result<bool, String> {
        self.update("providers", id, |v| {
            if !v["extra"].is_object() {
                v["extra"] = json!({});
            }
            v["extra"]["prompt_cache"] = enabled.into();
            true
        })
    }
    pub fn set_provider_streaming(&self, id: &str, enabled: bool) -> Result<bool, String> {
        self.update("providers", id, |v| {
            v["streaming"] = enabled.into();
            true
        })
    }
    pub fn get_api_key(&self, id: &str) -> String {
        self.get_api_credentials(id)
            .first()
            .map(|v| string(&v["key"]))
            .unwrap_or_default()
    }
    pub(crate) fn model_entry(
        model_id: &str,
        display_name: &str,
        context_window: i64,
        input_price: f64,
        output_price: f64,
    ) -> Value {
        let name = if display_name.is_empty() {
            normalize_model_name(model_id)
        } else {
            display_name.to_owned()
        };
        json!({"id":model_id,"display_name":name,"context_window":context_window,"input_price":input_price,"output_price":output_price})
    }
    pub fn add_model_to_provider(
        &self,
        id: &str,
        model_id: &str,
        display_name: &str,
        context_window: i64,
        input_price: f64,
        output_price: f64,
    ) -> Result<bool, String> {
        let entry = Self::model_entry(
            model_id,
            display_name,
            context_window,
            input_price,
            output_price,
        );
        self.update("providers", id, move |v| {
            replace_or_append(list_mut(&mut v["models"]), model_id, entry);
            true
        })
    }
    pub(crate) fn save_models(
        &self,
        id: &str,
        entries: JsonMap,
        removed: &BTreeSet<&str>,
    ) -> Result<(), String> {
        self.edit(|data| {
            let provider = list_mut(&mut data["providers"])
                .iter_mut()
                .find(|p| p["id"] == id)
                .ok_or_else(|| format!("Provider '{id}' not found"))?;
            let models = list_mut(&mut provider["models"]);
            models.retain(|model| {
                model["id"]
                    .as_str()
                    .is_none_or(|mid| !removed.contains(mid) && !entries.contains_key(mid))
            });
            models.extend(entries.into_values());
            if !removed.is_empty() {
                prune_routes(data, id, |mid| removed.contains(mid));
            }
            Ok(Some(()))
        })?;
        Ok(())
    }
    pub fn remove_model_from_provider(&self, id: &str, model_id: &str) -> Result<bool, String> {
        self.edit(|data| {
            let Some(provider) = list_mut(&mut data["providers"])
                .iter_mut()
                .find(|p| p["id"] == id)
            else {
                return Ok(None);
            };
            let models = list_mut(&mut provider["models"]);
            let count = models.len();
            models.retain(|m| m["id"] != model_id);
            if count == models.len() {
                return Ok(None);
            }
            prune_routes(data, id, |mid| mid == model_id);
            Ok(Some(()))
        })
        .map(|result| result.is_some())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn provider_and_catalog_removals_prune_all_routes_and_decision_models() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("apis.json");
        let config = ApiConfiguration::new(&path);
        let a = json!({"provider_id":"p","model_id":"a"});
        let b = json!({"provider_id":"p","model_id":"b"});
        let other = json!({"provider_id":"q","model_id":"a"});
        config
            ._save_apis(&json!({
                "providers":[{"id":"p","models":[{"id":"a"},{"id":"b"}]}],
                "routers":[
                    {"id":"one","routes":[a,other,b,a],"decision_route":a},
                    {"id":"two","routes":[b,a],"decision_route":b,"enabled":false},
                    {"id":"three","routes":[other],"decision_route":other}
                ]
            }))
            .unwrap();
        let update = json!({"models":[{"id":"b"}]});
        config
            .add_api_config("p", "P", "", update.as_object().unwrap())
            .unwrap();
        let routers = ApiConfiguration::new(&path).list_routers();
        assert_eq!(routers[0]["routes"], json!([other, b]));
        assert_eq!(routers[0]["decision_route"], Value::Null);
        assert_eq!(routers[1]["routes"], json!([b]));
        assert_eq!(routers[1]["decision_route"], b);
        assert!(config.remove_api_config("p").unwrap());
        let routers = ApiConfiguration::new(path).list_routers();
        assert_eq!(routers[0]["routes"], json!([other]));
        assert_eq!(routers[1]["routes"], json!([]));
        assert_eq!(routers[1]["decision_route"], Value::Null);
        assert_eq!(routers[1]["enabled"], false);
        assert_eq!(routers[2]["decision_route"], other);
    }

    #[test]
    fn router_round_count_preserves_json_integers_and_rejects_strings_and_floats() {
        let huge: Value = serde_json::from_str("18446744073709551616").unwrap();
        let routes = [json!({"provider_id":"example","model_id":"m"})];
        let temp = tempfile::tempdir().unwrap();
        let config = ApiConfiguration::new(temp.path().join("apis.json"));
        config.save_router("r", "", &routes).unwrap();
        let update = json!({"rounds": huge});
        assert!(config
            .set_router_settings("r", update.as_object().unwrap())
            .unwrap());
        config.reset_apis_cache();
        assert_eq!(config.get_router("r").unwrap()["rounds"], huge);
        for rounds in [json!(false), json!("2"), json!(2.0), json!(0), json!(-1)] {
            let update = json!({"rounds": rounds});
            assert!(config
                .set_router_settings("r", update.as_object().unwrap())
                .is_err());
        }
        let update = json!({"timeout_seconds":"2.5"});
        assert!(config
            .set_router_settings("r", update.as_object().unwrap())
            .is_err());
        assert_eq!(config.get_router("r").unwrap()["rounds"], huge);
    }

    #[test]
    fn config_parses_unicode_numeric_fields_and_migrates_legacy_context() {
        assert_eq!(_parse_balance(&json!(" ١_٢.٣٤ ")), 12.34);
        assert_eq!(_parse_rpm(&json!("１_００")), 100.0);
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("apis.json");
        let data = json!({"providers":[{"models":[
            {"id":"legacy","context_window":128000.0},
            {"id":"custom","display_name":"My model","context_window":128000.0}
        ]}]});
        fs::write(&path, data.to_string()).unwrap();
        let providers = ApiConfiguration::new(path).list_api_configs();
        let models = &providers[0]["models"];
        assert_eq!(models[0]["context_window"], DEFAULT_CONTEXT_LIMIT);
        assert_eq!(models[1]["context_window"], 128000.0);
    }

    #[test]
    fn invalid_numeric_metadata_prevents_overwriting_apis_until_repaired() {
        let temp = tempfile::tempdir().unwrap();
        let file = temp.path().join("apis.json");
        let config = ApiConfiguration::new(&file);
        let invalid = format!(
            r#"{{"providers":[{{"id":"old"}}],"extra":{}}}"#,
            "9".repeat(4301)
        );
        fs::write(&file, &invalid).unwrap();
        assert!(config.list_api_configs().is_empty());
        config
            .add_api_config("new", "New", "", &JsonMap::new())
            .unwrap();
        assert_eq!(fs::read_to_string(&file).unwrap(), invalid);
        fs::write(&file, r#"{"providers":[{"id":"old"}]}"#).unwrap();
        assert_eq!(config.list_api_configs()[0]["id"], "old");
    }
}
