use super::{
    base::{array, duration, or, Headers},
    config::{number, ApiConfiguration},
};
use crate::core::{
    model_mapper::{value_text, truthy},
    models::{
        constants::DEFAULT_CONTEXT_LIMIT, provider_definitions::ApiProviderDefinition,
        usage::int_value,
    },
};
use serde_json::{json, Value};

fn local(definition: &ApiProviderDefinition) -> bool {
    matches!(definition.id.as_str(), "ollama" | "lmstudio")
        || ["localhost", "127.0.0.1", "0.0.0.0"]
            .iter()
            .any(|host| definition.base_url.contains(host))
}
fn explicit_ollama(d: &ApiProviderDefinition) -> bool {
    d.r#type.eq_ignore_ascii_case("ollama")
        || d.api_format.eq_ignore_ascii_case("ollama")
        || d.extra
            .get("api")
            .and_then(Value::as_str)
            .is_some_and(|s| s.eq_ignore_ascii_case("ollama"))
}
pub fn discovery_available(definition: &ApiProviderDefinition) -> bool {
    local(definition)
        || explicit_ollama(definition)
        || definition.base_url.contains("11434")
        || !matches!(definition.id.as_str(), "anthropic" | "google")
}
pub fn sync_prices(definition: &ApiProviderDefinition, model: &Value) -> (f64, f64) {
    if matches!(
        definition.id.as_str(),
        "openai" | "anthropic" | "google" | "xai"
    ) {
        (0., 0.)
    } else {
        (
            number(&model["input_price"]).unwrap_or_default(),
            number(&model["output_price"]).unwrap_or_default(),
        )
    }
}
enum CatalogError {
    Http(reqwest::Error),
    Message(String),
}
impl CatalogError {
    fn message(self) -> String {
        match self {
            Self::Http(e) => e.to_string(),
            Self::Message(s) => s,
        }
    }
}
impl From<reqwest::Error> for CatalogError {
    fn from(e: reqwest::Error) -> Self {
        Self::Http(e)
    }
}
async fn fetch(url: String, headers: &Headers, timeout: i64) -> Result<Value, CatalogError> {
    let client = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(duration(30.))
        .read_timeout(duration(timeout as f64))
        .build()?;
    let mut request = client.get(url);
    for (k, v) in headers {
        request = request.header(k, v);
    }
    let response = request.send().await?;
    if response.status().as_u16() != 200 {
        let status = response.status().as_u16();
        let text: String = response.text().await?.chars().take(300).collect();
        return Err(CatalogError::Message(format!("HTTP {status}: {text}")));
    }
    Ok(response.json().await?)
}
fn context(v: &Value) -> Result<i64, String> {
    int_value(v).ok_or_else(|| format!("invalid literal for int() with base 10: '{}'", value_text(v)))
}
fn price(v: &Value) -> Option<f64> {
    let value = if truthy(v) { number(v)? } else { 0. };
    Some(if value > 0. && value < 0.001 {
        value * 1_000_000.
    } else {
        value
    })
}
pub fn normalize_openai_catalog(data: &Value) -> Result<Vec<Value>, String> {
    let items = if data.is_object() {
        &data["data"]
    } else {
        data
    };
    let Some(items) = items.as_array() else {
        return Err(format!(
            "Unexpected response format: {}",
            value_text(data).chars().take(300).collect::<String>()
        ));
    };
    let mut output = vec![];
    for item in items.iter().filter(|v| v.is_object()) {
        let id = or(&item["id"], or(&item["model"], item["name"].clone()));
        if !truthy(&id) {
            continue;
        }
        let context_window = or(
            &item["context_length"],
            or(
                &item["context_window"],
                or(
                    &item["top_provider"]["context_length"],
                    DEFAULT_CONTEXT_LIMIT,
                ),
            ),
        );
        let pricing = &item["pricing"];
        let (input, output_price) = price(&pricing["prompt"])
            .zip(price(&pricing["completion"]))
            .unwrap_or_default();
        output.push(json!({"id":id,"display_name":or(&item["name"],or(&item["display_name"],id.clone())),
            "context_window":context(&context_window)?,"input_price":input,"output_price":output_price}));
    }
    Ok(output)
}
pub async fn fetch_openai_catalog(
    base_url: &str,
    headers: &Headers,
    timeout: i64,
) -> Result<Vec<Value>, String> {
    let data = fetch(
        format!("{}/models", base_url.trim_end_matches('/')),
        headers,
        timeout,
    )
    .await
    .map_err(CatalogError::message)?;
    normalize_openai_catalog(&data)
}
pub async fn fetch_ollama_catalog(base_url: &str, timeout: i64) -> Result<Vec<Value>, String> {
    let base = base_url.trim_end_matches('/');
    let url = format!("{}/api/tags", base.strip_suffix("/v1").unwrap_or(base));
    let data = fetch(url, &Headers::new(), timeout)
        .await
        .map_err(CatalogError::message)?;
    let mut output = vec![];
    for model in array(&data["models"]).iter().filter(|m| m.is_object()) {
        let name = or(&model["name"], model["model"].clone());
        if !truthy(&name) {
            continue;
        }
        let window = context(&or(&model["details"]["context_length"], 32768))?;
        let size = number(&model["size"]).unwrap_or_default() / 1073741824.;
        let display = if size != 0. {
            format!("{} ({size:.1}GB)", value_text(&name))
        } else {
            value_text(&name)
        };
        output.push(json!({"id":name,"display_name":display,"context_window":window,"input_price":0.0,"output_price":0.0}));
    }
    Ok(output)
}
pub async fn discover_models(
    definition: &ApiProviderDefinition,
    configuration: &ApiConfiguration,
) -> Result<Vec<Value>, String> {
    if !discovery_available(definition) {
        return Err(format!(
            "Провайдер '{}' не предоставляет endpoint /models. Модели нужно добавлять вручную.",
            definition.id
        ));
    }
    let timeout = if definition.timeout != 0 {
        definition.timeout
    } else {
        30
    };
    if explicit_ollama(definition)
        || definition.id == "ollama"
        || definition.base_url.contains("11434")
    {
        return fetch_ollama_catalog(&definition.base_url, timeout).await;
    }
    let is_local = local(definition);
    let mut headers = Headers::from([("Content-Type".into(), "application/json".into())]);
    headers.extend(definition.default_headers.clone());
    if definition.requires_auth {
        let key = configuration.get_api_key(&definition.id);
        if key.is_empty() && !is_local {
            return Err(format!("API ключ для '{}' не установлен", definition.id));
        }
        if !key.is_empty() {
            let auth = if definition.auth_prefix.is_empty() {
                key
            } else {
                format!("{} {key}", definition.auth_prefix)
            };
            let name = if definition.auth_header.is_empty() {
                "Authorization"
            } else {
                &definition.auth_header
            };
            headers.insert(name.into(), auth);
        }
    }
    let url = format!("{}/models", definition.base_url.trim_end_matches('/'));
    match fetch(url,&headers,timeout).await{
        Ok(data)=>normalize_openai_catalog(&data),
        Err(CatalogError::Http(e))if is_local&&(e.is_connect()||e.is_timeout())=>Err(format!("Local server not reachable at {}. Start the server (e.g. 'ollama serve' or LM Studio) and retry.",definition.base_url)),
        Err(e)=>Err(e.message()),
    }
}
