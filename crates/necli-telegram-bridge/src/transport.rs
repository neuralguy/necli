//! Telegram transport. Frankenstein owns every Bot API call, including uploads.
//! Telegram's separate file download endpoint serves bytes, not Bot API envelopes.
use super::{
    bridge::{TelegramApi, Upload},
    request,
    rich_delivery::TelegramError as Error,
    rich_format::{_adapt_rich_response, telegram_json},
    updates,
};
use frankenstein::{
    client_reqwest::Bot,
    response::{ErrorResponse, MethodResponse},
    Error as SdkError,
};
use futures::{future::BoxFuture, StreamExt};
use parking_lot::RwLock;
use reqwest13::{self as reqwest, Client, Url};
use serde::Serialize;
use serde_json::Value;
use std::{path::Path, time::Duration};

const BOT_REQUEST_TIMEOUT: Duration = Duration::from_secs(60);
type ApiResult<T> = Result<T, Error>;
type Response<T> = Result<T, String>;

/// Adapt typed SDK replies to the common bridge used by real and injected bots.
pub(super) fn result<T: Serialize>(reply: MethodResponse<T>) -> Result<Value, SdkError> {
    if !reply.ok {
        return Err(SdkError::Api(ErrorResponse {
            ok: false,
            error_code: 0,
            description: reply.description.unwrap_or_default(),
            parameters: None,
        }));
    }
    // Never include a Telegram reply or upload details in a diagnostic.
    serde_json::to_value(reply.result).map_err(|source| SdkError::JsonDecode {
        source,
        input: String::new(),
    })
}

fn deadline(method: &str, body: &Value) -> Duration {
    let extra = if method == "getUpdates" {
        body["timeout"].as_u64().unwrap_or_default().min(600)
    } else {
        0
    };
    BOT_REQUEST_TIMEOUT + Duration::from_secs(extra)
}

fn invalid_reply() -> Error {
    Error::Network("Telegram returned an invalid response".into())
}

/// A scoped SDK client. Don't derive Debug: Bot::api_url contains the token.
pub struct NativeBot {
    id: i64,
    token: String,
    bot: RwLock<Bot>,
    files: Url,
}

impl NativeBot {
    pub fn new(token: &str, proxy: &str) -> Response<Self> {
        Self::connect(token, proxy, frankenstein::BASE_API_URL)
    }

    /// Local-only endpoint for exercising the real SDK without a bot account.
    #[doc(hidden)]
    pub fn for_loopback(
        token: &str,
        proxy: &str,
        endpoint: std::net::SocketAddr,
    ) -> Response<Self> {
        if !endpoint.ip().is_loopback() {
            return Err("Expected a loopback test endpoint".into());
        }
        Self::connect(token, proxy, &format!("http://{endpoint}/bot"))
    }

    fn connect(token: &str, proxy: &str, api_prefix: &str) -> Response<Self> {
        let (prefix, secret) = token.split_once(':').ok_or("Token is invalid!")?;
        let id: i64 = prefix.parse().map_err(|_| "Token is invalid!")?;
        if id <= 0
            || !prefix.bytes().all(|b| b.is_ascii_digit())
            || secret.is_empty()
            || !secret
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        {
            return Err("Token is invalid!".into());
        }
        let bot = Bot::builder()
            .api_url(format!("{api_prefix}{token}"))
            .client(Self::client(proxy)?)
            .build();
        let mut files = Url::parse(&bot.api_url).map_err(|_| "Invalid Telegram endpoint")?;
        files.set_path(&format!("/file{}", files.path()));
        Ok(Self {
            id,
            token: token.to_owned(),
            bot: RwLock::new(bot),
            files,
        })
    }

    fn client(proxy: &str) -> Response<Client> {
        let explicit = std::env::var_os("SSL_CERT_FILE").filter(|p| !p.is_empty());
        let roots = Self::tls_roots(explicit.as_deref().map(Path::new))?;
        let route = if proxy.is_empty() {
            None
        } else {
            Some(
                reqwest::Proxy::all(Self::proxy_url(proxy).as_ref())
                    .map_err(|_| "Invalid Telegram proxy")?,
            )
        };
        let build = |mut certificates: Vec<reqwest::Certificate>| -> Response<Client> {
            // reqwest 0.13 otherwise uses only platform trust. Retain the
            // previous WebPKI bundle even on systems without a CA package.
            for cert in webpki_root_certs::TLS_SERVER_ROOT_CERTS {
                certificates.push(
                    reqwest::Certificate::from_der(cert.as_ref())
                        .map_err(|_| "Invalid bundled Telegram certificate")?,
                );
            }
            let mut builder = Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .retry(reqwest::retry::never())
                .tls_certs_only(certificates);
            if let Some(route) = &route {
                builder = builder.proxy(route.clone());
            }
            builder.build().map_err(|e| e.without_url().to_string())
        };
        let system_roots = explicit.is_none() && !roots.is_empty();
        match build(roots) {
            // A system bundle may contain a certificate rustls cannot load.
            // Never ignore an explicit trust configuration.
            Err(_) if system_roots => build(Vec::new()),
            Err(_) if explicit.is_some() => {
                Err("Could not initialize Telegram with the configured TLS bundle".into())
            }
            result => result,
        }
    }

    pub(super) fn proxy_url(proxy: &str) -> std::borrow::Cow<'_, str> {
        // Resolve the Bot API hostname through the proxy even for socks5 URLs
        match proxy.split_once(':') {
            Some((scheme, tail))
                if scheme.eq_ignore_ascii_case("socks")
                    || scheme.eq_ignore_ascii_case("socks5")
                    || scheme.eq_ignore_ascii_case("socks5h") =>
            {
                format!("socks5h:{tail}").into()
            }
            Some((scheme, tail))
                if scheme.eq_ignore_ascii_case("socks4")
                    || scheme.eq_ignore_ascii_case("socks4a") =>
            {
                format!("socks4a:{tail}").into()
            }
            _ => proxy.into(),
        }
    }
    fn read_tls_bundle(path: &Path) -> Response<Vec<reqwest::Certificate>> {
        let pem = std::fs::read(path)
            .map_err(|_| "Could not read the configured Telegram TLS certificates")?;
        let roots = reqwest::Certificate::from_pem_bundle(&pem)
            .map_err(|_| "Invalid Telegram TLS certificate bundle")?;
        if roots.is_empty() {
            return Err("The Telegram TLS certificate bundle contains no certificates".into());
        }
        Ok(roots)
    }
    pub(super) fn tls_roots(explicit: Option<&Path>) -> Response<Vec<reqwest::Certificate>> {
        if let Some(path) = explicit {
            return Self::read_tls_bundle(path);
        }
        // Keep the bundled WebPKI roots on every OS. Include locally trusted
        // authorities from the system PEM bundle when present on Unix.
        #[cfg(unix)]
        for bundle in [
            "/etc/ssl/certs/ca-certificates.crt",
            "/etc/pki/tls/certs/ca-bundle.crt",
            "/etc/ssl/ca-bundle.pem",
            "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
            "/etc/ssl/cert.pem",
        ] {
            if let Ok(roots) = Self::read_tls_bundle(Path::new(bundle)) {
                return Ok(roots);
            }
        }
        Ok(Vec::new())
    }

    fn redact(&self, message: &str) -> String {
        // A proxy can echo the original URL in an API description.
        message
            .replace(&self.token, "[redacted]")
            .replace(&self.token.replace(':', "%3A"), "[redacted]")
            .replace(&self.token.replace(':', "%3a"), "[redacted]")
    }

    fn network(&self, error: reqwest::Error) -> Error {
        Error::Network(self.redact(&error.without_url().to_string()))
    }

    fn api_error(&self, code: u64, description: &str, wait: Option<u64>) -> Error {
        let message = self.redact(description);
        if let Some(wait) = wait {
            return Error::RetryAfter {
                retry_after: Duration::from_secs(wait),
                message,
            };
        }
        match code {
            400 => Error::BadRequest(message),
            401 => Error::Unauthorized(message),
            403 => Error::Forbidden(message),
            404 => Error::NotFound(message),
            409 => Error::Conflict(message),
            413 => Error::EntityTooLarge(message),
            500..=599 => Error::Server(message),
            _ => Error::Api(message),
        }
    }

    /// The SDK expects a complete Message, User, etc. Telegram may add a new
    /// update variant, and Bot API proxies can return just a message ID. Reuse
    /// the received envelope rather than repeating a potentially delivered call.
    fn recover(&self, method: &str, input: &str) -> ApiResult<Value> {
        let envelope = telegram_json(input).map_err(|_| invalid_reply())?;
        if envelope["ok"] == false {
            // HTTP 200 with ok=false goes through the SDK success decoder.
            // Also preserve waits wider than the SDK's u16 retry_after.
            let code = envelope["error_code"].as_u64().ok_or_else(invalid_reply)?;
            return Err(self.api_error(
                code,
                envelope["description"].as_str().unwrap_or_default(),
                envelope["parameters"]["retry_after"].as_u64(),
            ));
        }
        let reply: MethodResponse<Value> =
            serde_json::from_value(envelope).map_err(|_| invalid_reply())?;
        let value = reply.result;
        let has_id = |entry: &Value| entry["message_id"].as_i64().is_some();
        let usable = match method {
            "getMe" => {
                value["id"].as_i64().is_some_and(|id| id > 0)
                    && value.get("is_bot").is_none_or(|flag| flag == true)
                    && value["username"].as_str().is_some_and(|s| !s.is_empty())
            }
            "getUpdates" => value.is_array(),
            "getFile" => value["file_id"].is_string() || value["file_path"].is_string(),
            "createForumTopic" => value["message_thread_id"].as_i64().is_some(),
            "sendMediaGroup" => value
                .as_array()
                .is_some_and(|items| items.iter().all(has_id)),
            "sendMessage"
            | "sendRichMessage"
            | "sendPhoto"
            | "sendDocument"
            | "editMessageText"
            | "editMessageReplyMarkup"
            | "editMessageMedia" => has_id(&value),
            _ => false,
        };
        usable.then_some(value).ok_or_else(invalid_reply)
    }

    fn finish(&self, method: &str, reply: Result<Value, SdkError>) -> ApiResult<Value> {
        match reply {
            Ok(mut value) => {
                if method == "getUpdates" {
                    _adapt_rich_response(&mut value);
                }
                Ok(value)
            }
            Err(SdkError::Api(error)) if !error.ok => Err(self.api_error(
                error.error_code,
                &error.description,
                error.parameters.and_then(|p| p.retry_after).map(u64::from),
            )),
            Err(SdkError::HttpReqwest(error)) => Err(self.network(error)),
            Err(SdkError::JsonDecode { input, .. }) => self.recover(method, &input),
            Err(SdkError::JsonEncode { .. }) => Err(Error::Api("Invalid Telegram request".into())),
            Err(SdkError::ReadFile(_)) => Err(Error::Api("Could not read Telegram upload".into())),
            Err(_) => Err(invalid_reply()),
        }
    }

    fn file_url(&self, path: &str) -> ApiResult<Url> {
        // Treat file_path as data, not a URL that can switch hosts or escape
        // the file endpoint. Telegram commonly returns nested directories.
        let mut url = self.files.clone();
        let invalid = || Error::Api("Invalid Telegram file path".into());
        {
            let mut segments = url.path_segments_mut().map_err(|_| invalid())?;
            for component in path.split('/') {
                if matches!(component, "" | "." | "..") {
                    return Err(invalid());
                }
                segments.push(component);
            }
        }
        Ok(url)
    }
}

impl TelegramApi for NativeBot {
    fn id(&self) -> i64 {
        self.id
    }

    fn set_proxy(&self, proxy: &str) -> Response<()> {
        // Build outside the lock. A bad route must leave the previous one live.
        let client = Self::client(proxy)?;
        self.bot.write().client = client;
        Ok(())
    }

    fn call<'a>(
        &'a self,
        method: &'a str,
        body: Value,
        files: Vec<Upload>,
    ) -> BoxFuture<'a, ApiResult<Value>> {
        Box::pin(async move {
            let bot = self.bot.read().clone();
            let limit = deadline(method, &body);
            let dispatch = async {
                match method {
                    "getMe" | "getUpdates" | "getFile" | "deleteWebhook" => {
                        updates::call(&bot, method, body).await
                    }
                    _ => request::call(&bot, method, body, files).await,
                }
            };
            let reply = tokio::time::timeout(limit, dispatch)
                .await
                .map_err(|_| Error::Network("Telegram request timed out".into()))?;
            self.finish(method, reply)
        })
    }

    fn download<'a>(&'a self, path: &'a str) -> BoxFuture<'a, ApiResult<Vec<u8>>> {
        Box::pin(async move {
            let client = self.bot.read().client.clone();
            let response = client
                .get(self.file_url(path)?)
                .timeout(BOT_REQUEST_TIMEOUT)
                .send()
                .await
                .map_err(|error| self.network(error))?
                .error_for_status()
                .map_err(|error| self.network(error))?;
            if !response.status().is_success() {
                return Err(invalid_reply());
            }
            let mut stream = response.bytes_stream();
            let mut bytes = Vec::new();
            while let Some(chunk) = stream.next().await {
                bytes.extend_from_slice(&chunk.map_err(|error| self.network(error))?);
            }
            Ok(bytes)
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn local() -> NativeBot {
        NativeBot::for_loopback("123:test", "", "127.0.0.1:8080".parse().unwrap()).unwrap()
    }

    #[test]
    fn only_long_polling_extends_the_deadline() {
        assert_eq!(deadline("getUpdates", &json!({})), BOT_REQUEST_TIMEOUT);
        assert_eq!(
            deadline("getUpdates", &json!({"timeout":10})),
            Duration::from_secs(70)
        );
        assert_eq!(
            deadline("getUpdates", &json!({"timeout":u64::MAX})),
            Duration::from_secs(660)
        );
        assert_eq!(
            deadline("sendMessage", &json!({"timeout":10})),
            BOT_REQUEST_TIMEOUT
        );
    }

    #[test]
    fn file_path_is_data_and_cannot_change_endpoint() {
        let client = local();
        let url = client.file_url("photos/a b#1?.jpg").unwrap();
        assert_eq!(
            url.as_str(),
            "http://127.0.0.1:8080/file/bot123:test/photos/a%20b%231%3F.jpg"
        );
        for path in [
            "",
            "/tmp/file",
            "../file",
            "x/./y",
            "https://example.com/file",
        ] {
            assert!(client.file_url(path).is_err());
        }
    }

    #[test]
    fn partial_response_requires_evidence_of_delivery() {
        let client = local();
        let valid = r#"{"ok":true,"result":{"message_id":11}}"#;
        assert_eq!(
            client.recover("sendPhoto", valid).unwrap()["message_id"],
            11
        );
        assert!(client
            .recover("getMe", r#"{"ok":true,"result":{"id":123}}"#)
            .is_err());
        for malformed in [
            r#"{"ok":true,"result":{}}"#,
            r#"{"ok":true,"result":null}"#,
            r#"{"ok":false,"result":{"message_id":11}}"#,
            r#"{"result":{"message_id":11}}"#,
            "123:test",
        ] {
            assert_eq!(client.recover("sendPhoto", malformed), Err(invalid_reply()));
        }
    }

    #[test]
    fn large_explicit_retry_and_encoded_token_are_handled_without_leaks() {
        let client = local();
        let reply = json!({
            "ok": false,
            "error_code": 429,
            "description": "retry 123%3Atest /bot123:test 123%3atest",
            "parameters": {"retry_after": 70000}
        });
        assert_eq!(
            client.recover("sendMessage", &reply.to_string()),
            Err(Error::RetryAfter {
                retry_after: Duration::from_secs(70000),
                message: "retry [redacted] /bot[redacted] [redacted]".into()
            })
        );
    }
}
