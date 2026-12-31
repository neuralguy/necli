use super::{
    base::{BaseProvider, Headers, Provider},
    config::{number, ApiConfiguration},
};
use crate::core::{
    model_mapper::value_repr,
    models::{primitives::JsonMap, provider_definitions::ApiProviderDefinition},
};
use serde_json::Value;
use std::{
    ops::{Deref, DerefMut},
    sync::Arc,
};

#[derive(Clone)]
pub struct CustomHttpProvider {
    pub base: BaseProvider,
    pub _requires_auth: bool,
    pub _auth_header: String,
    pub _auth_prefix: String,
    pub _default_headers: Headers,
    pub _extra_body: JsonMap,
}
impl Deref for CustomHttpProvider {
    type Target = BaseProvider;
    fn deref(&self) -> &Self::Target {
        &self.base
    }
}
impl DerefMut for CustomHttpProvider {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.base
    }
}
impl CustomHttpProvider {
    pub fn new(model: impl Into<String>) -> Self {
        Self {
            base: BaseProvider::new(model),
            _requires_auth: true,
            _auth_header: "Authorization".into(),
            _auth_prefix: "Bearer".into(),
            _default_headers: Headers::new(),
            _extra_body: JsonMap::new(),
        }
    }
}
impl Provider for CustomHttpProvider {
    fn base_mut(&mut self) -> &mut BaseProvider {
        &mut self.base
    }
    fn pin_credentials(&mut self, credentials: Vec<Value>, requires_auth: bool) {
        self.base.pin_credentials(credentials, requires_auth);
        self._requires_auth = requires_auth;
    }
    fn base(&self) -> &BaseProvider {
        &self.base
    }
    fn fork(&self) -> Arc<dyn Provider> {
        Arc::new(Self {
            base: self.base.request_copy(),
            ..self.clone()
        })
    }
    fn _get_headers(&self) -> Headers {
        let mut headers = Headers::from([("Content-Type".into(), "application/json".into())]);
        headers.extend(self._default_headers.clone());
        if self._requires_auth {
            let key = self._get_api_key();
            if !key.is_empty() {
                let full = if self._auth_prefix.is_empty() {
                    key
                } else {
                    format!("{} {key}", self._auth_prefix)
                };
                headers.insert(self._auth_header.clone(), full);
            }
        }
        headers
    }
    fn _build_params(&self, kwargs: &JsonMap) -> JsonMap {
        let mut params = self.base._build_params(kwargs);
        for (k, v) in &self._extra_body {
            params.entry(k.clone()).or_insert_with(|| v.clone());
        }
        params
    }
}

fn cache_factor_error(value: &Value) -> String {
    let kind = match value {
        Value::Null => "NoneType",
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
        _ => {
            return format!(
                "ValueError: could not convert string to float: {}",
                value_repr(value)
            )
        }
    };
    format!("TypeError: float() argument must be a string or a real number, not '{kind}'")
}

pub fn create_custom_provider(
    definition: &ApiProviderDefinition,
    model_id: &str,
    configuration: Arc<ApiConfiguration>,
    kwargs: &JsonMap,
) -> Result<CustomHttpProvider, String> {
    let actual = definition
        .get_model_info(model_id)
        .map(|m| m.id.as_str())
        .unwrap_or(model_id);
    let mut url = url::Url::parse(&definition.base_url)
        .map_err(|error| format!("Invalid provider base URL: {error}"))?;
    if !matches!(url.scheme(), "http" | "https") || !url.has_host() {
        return Err("Provider requires an absolute HTTP or HTTPS base URL".into());
    }
    url.set_fragment(None);
    let path = url.path().trim_end_matches('/');
    let base = path.strip_suffix("/chat/completions").unwrap_or(path);
    url.set_path(&format!("{base}/chat/completions"));
    let mut p = CustomHttpProvider::new(actual);
    p.base.configuration = Some(configuration.clone());
    p.base.apply_options(kwargs);
    p.timeout = if definition.timeout != 0 {
        definition.timeout
    } else {
        300
    };
    p._api_url = url.into();
    p._provider_name = definition.name.clone();
    p._provider_id = definition.id.clone();
    p._proxy = definition.proxy.clone();
    *p._api_credentials.write() = configuration.get_api_credentials(&definition.id);
    p._requires_auth = definition.requires_auth;
    if !definition.auth_header.is_empty() {
        p._auth_header = definition.auth_header.clone();
    }
    p._auth_prefix = definition.auth_prefix.clone();
    p._default_headers = definition.default_headers.clone();
    p.streaming = definition.streaming;
    let extra = &definition.extra;
    p._prompt_cache_enabled = match extra.get("prompt_cache") {
        None => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::String(s)) => s.eq_ignore_ascii_case("on"),
        Some(value) => {
            return Err(format!(
                "ValueError: Provider {} has invalid prompt_cache value: {}",
                definition.id,
                value_repr(value)
            ))
        }
    };
    for (key, field) in [
        ("cache_creation_factor", &mut p.base._cache_creation_factor),
        ("cache_read_factor", &mut p.base._cache_read_factor),
    ] {
        if let Some(value) = extra.get(key) {
            *field = number(value).ok_or_else(|| cache_factor_error(value))?;
        }
    }
    p._extra_body = extra
        .get("extra_body")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    if let Some(reasoning) = extra.get("reasoning_models").and_then(|v| v.get(actual)) {
        p._extra_body.insert("reasoning".into(), reasoning.clone());
    }
    log::debug!(
        "Created custom provider: {} / {actual} @ {}",
        definition.name,
        p._api_url
    );
    Ok(p)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn malformed_cache_prices_keep_their_conversion_error_types() {
        assert_eq!(
            cache_factor_error(&Value::Null),
            "TypeError: float() argument must be a string or a real number, not 'NoneType'"
        );
        assert_eq!(
            cache_factor_error(&Value::from("bad price")),
            "ValueError: could not convert string to float: 'bad price'"
        );
    }
}
