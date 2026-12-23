use super::super::{
    base::{duration, get, map, normalize_proxy_url, or},
    config::number,
};
use crate::infrastructure::persistence::windows_acl::secure_private_path;
use crate::{
    core::{
        model_mapper::{truthy, value_text},
        models::primitives::JsonMap,
    },
    infrastructure::{
        configuration::paths,
        persistence::atomic::{atomic_write_json, lock_file},
    },
};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use rand::RngCore;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::Path;
use std::{
    fmt, fs,
    path::PathBuf,
    sync::{Arc, LazyLock},
    time::{SystemTime, UNIX_EPOCH},
};
use subtle::ConstantTimeEq;
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    net::TcpListener,
    sync::{oneshot, Mutex as AsyncMutex},
};
use url::Url;

pub const OAUTH_ISSUER: &str = "https://auth.openai.com";
pub const OAUTH_CLIENT_ID: &str = "app_EMoamEEZ73f0CkXaXp7hrann";
pub const OAUTH_CALLBACK_PORT: u16 = 1455;
pub const OAUTH_SCOPES: &str =
    "openid profile email offline_access api.connectors.read api.connectors.invoke";
pub const CHATGPT_RESPONSES_URL: &str = "https://chatgpt.com/backend-api/codex/responses";
static AUTH_LOCK: Mutex<()> = Mutex::new(());
static REFRESH_LOCK: AsyncMutex<()> = AsyncMutex::const_new(());
static ACTIVE_CALLBACK: Mutex<Option<oneshot::Sender<()>>> = Mutex::new(None);
static CALLBACK_LOCK: AsyncMutex<()> = AsyncMutex::const_new(());
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChatGPTAuthError(pub String);
impl fmt::Display for ChatGPTAuthError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for ChatGPTAuthError {}
impl From<String> for ChatGPTAuthError {
    fn from(s: String) -> Self {
        Self(s)
    }
}
impl From<&str> for ChatGPTAuthError {
    fn from(s: &str) -> Self {
        Self(s.to_owned())
    }
}
impl From<std::io::Error> for ChatGPTAuthError {
    fn from(e: std::io::Error) -> Self {
        Self(e.to_string())
    }
}
pub type AuthResult<T> = Result<T, ChatGPTAuthError>;
pub type TokenRequest =
    Arc<dyn Fn(JsonMap, String) -> BoxFuture<'static, AuthResult<JsonMap>> + Send + Sync>;
fn now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
fn string(data: &JsonMap, key: &str) -> String {
    data.get(key)
        .filter(|v| truthy(v))
        .map(value_text)
        .unwrap_or_default()
}
pub fn _decode_jwt_claims(token: &str) -> JsonMap {
    token
        .split('.')
        .nth(1)
        .and_then(|s| URL_SAFE_NO_PAD.decode(s.trim_end_matches('=')).ok())
        .and_then(|data| serde_json::from_slice::<JsonMap>(&data).ok())
        .unwrap_or_default()
}
pub fn _account_id(tokens: &[&str]) -> String {
    for token in tokens {
        let claims = Value::Object(_decode_jwt_claims(token));
        for id in [
            &claims["chatgpt_account_id"],
            &claims["https://api.openai.com/auth"]["chatgpt_account_id"],
        ] {
            if let Some(s) = id.as_str().filter(|s| !s.is_empty()) {
                return s.into();
            }
        }
        if let Some(s) = claims["organizations"][0]["id"].as_str() {
            return s.into();
        }
    }
    String::new()
}
pub fn _stored_tokens(payload: &JsonMap, previous: Option<&JsonMap>) -> JsonMap {
    let empty = JsonMap::new();
    let previous = previous.unwrap_or(&empty);
    let resolve = |data: &JsonMap, key: &str| {
        data.get(key)
            .filter(|v| truthy(v))
            .map(value_text)
            .unwrap_or_else(|| string(previous, key))
    };
    let access = resolve(payload, "access_token");
    let id_token = resolve(payload, "id_token");
    let refresh = resolve(payload, "refresh_token");
    let expires_in = payload
        .get("expires_in")
        .filter(|v| truthy(v))
        .and_then(number)
        .unwrap_or(3600.);
    let id_claims = _decode_jwt_claims(&id_token);
    let expires_at = _decode_jwt_claims(&access)
        .get("exp")
        .and_then(Value::as_f64)
        .unwrap_or_else(|| now() + expires_in);
    let mut account_id = _account_id(&[&id_token, &access]);
    if account_id.is_empty() {
        account_id = string(previous, "account_id");
    }
    map(
        json!({"access_token":access,"refresh_token":refresh,"id_token":id_token,"account_id":account_id,
          "email":resolve(&id_claims,"email"),"expires_at":expires_at}),
    )
}
/// An explicit path and issuer let separate runtimes and tests use isolated
/// account files without ever replacing the process's actual credentials.
pub type PathSecurity = Arc<dyn Fn(&Path, bool) -> std::io::Result<()> + Send + Sync>;
#[derive(Clone)]
pub struct ChatGPTAuth {
    path_security: Option<PathSecurity>,
    pub file: PathBuf,
    pub token_request: TokenRequest,
}
pub static DEFAULT_AUTH: LazyLock<Arc<ChatGPTAuth>> =
    LazyLock::new(|| Arc::new(ChatGPTAuth::new(paths::CHATGPT_AUTH_FILE.clone())));
impl ChatGPTAuth {
    pub fn new(path: impl Into<PathBuf>) -> Self {
        Self {
            file: path.into(),
            path_security: if cfg!(windows) {
                Some(Arc::new(secure_private_path))
            } else {
                None
            },
            token_request: Arc::new(|data, proxy| {
                Box::pin(async move { _token_request(&data, &proxy).await })
            }),
        }
    }
    fn accounts(&self) -> AuthResult<JsonMap> {
        if !self.file.exists() {
            return Ok(JsonMap::new());
        }
        let data = fs::read_to_string(&self.file)
            .map_err(|e| format!("Cannot read ChatGPT credentials: {e}"))?;
        let mut data: Value = serde_json::from_str(&data)
            .map_err(|e| format!("Cannot read ChatGPT credentials: {e}"))?;
        if data.is_object() && data.get("accounts").is_none() {
            data = json!({"chatgpt":data});
        } else if data.is_object() {
            data = data["accounts"].take();
        }
        match data {
            Value::Object(accounts) if accounts.values().all(Value::is_object) => Ok(accounts),
            _ => Err("ChatGPT credentials file is invalid".into()),
        }
    }
    pub fn load_chatgpt_auth(&self, id: &str) -> AuthResult<Option<JsonMap>> {
        let _lock = AUTH_LOCK.lock();
        Ok(self.accounts()?.shift_remove(id).map(map))
    }
    pub fn with_path_security(mut self, secure: PathSecurity) -> Self {
        self.path_security = Some(secure);
        self
    }
    fn protect_before(&self) -> AuthResult<()> {
        if let Some(secure) = &self.path_security {
            if let Some(parent) = self.file.parent() {
                fs::create_dir_all(parent)?;
                secure(parent, true)?;
            }
            if self.file.exists() {
                secure(&self.file, false)?;
            }
        }
        Ok(())
    }
    fn persist(&self, accounts: JsonMap) -> AuthResult<()> {
        atomic_write_json(&self.file, &json!({"accounts":accounts}))?;
        if let Some(secure) = &self.path_security {
            secure(&self.file, false)?;
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&self.file, fs::Permissions::from_mode(0o600))?;
        }
        Ok(())
    }
    pub fn save_chatgpt_auth(&self, id: &str, record: &JsonMap) -> AuthResult<()> {
        let _lock = AUTH_LOCK.lock();
        let _file = lock_file(self.file.with_extension("lock"))?;
        self.protect_before()?;
        let mut accounts = self.accounts()?;
        accounts.insert(id.into(), Value::Object(record.clone()));
        self.persist(accounts)
    }
    pub fn clear_chatgpt_auth(&self, id: &str) -> AuthResult<bool> {
        let _lock = AUTH_LOCK.lock();
        let _file = lock_file(self.file.with_extension("lock"))?;
        if self.file.exists() {
            self.protect_before()?;
        }
        let mut accounts = self.accounts()?;
        if accounts.shift_remove(id).is_none() {
            return Ok(false);
        }
        if accounts.is_empty() {
            fs::remove_file(&self.file)?;
        } else {
            self.persist(accounts)?;
        }
        Ok(true)
    }
    pub fn chatgpt_auth_status(&self, id: &str) -> JsonMap {
        match self.load_chatgpt_auth(id) {
            Err(e) => map(json!({"authenticated":false,"error":e.to_string()})),
            Ok(Some(auth)) if !auth.is_empty() => map(json!({
                "authenticated":auth.get("access_token").is_some_and(truthy)&&auth.get("refresh_token").is_some_and(truthy),
                "account_id":string(&auth,"account_id"),"email":string(&auth,"email"),
                "expires_at":auth.get("expires_at").and_then(number).unwrap_or_default()
            })),
            _ => map(json!({"authenticated":false})),
        }
    }
    pub async fn get_chatgpt_access(
        &self,
        id: &str,
        force_refresh: bool,
        proxy: &str,
    ) -> AuthResult<(String, String)> {
        let mut auth = self
            .load_chatgpt_auth(id)?
            .filter(|m| m.get("access_token").is_some_and(truthy))
            .ok_or("ChatGPT is not connected. Open /api and sign in with ChatGPT.")?;
        let expiry = |v: &JsonMap| v.get("expires_at").and_then(number).unwrap_or_default();
        if force_refresh || expiry(&auth) <= now() + 300. {
            let previous = string(&auth, "access_token");
            let _refresh = REFRESH_LOCK.lock().await;
            let current = self
                .load_chatgpt_auth(id)?
                .filter(|m| !m.is_empty())
                .ok_or("ChatGPT is not connected. Open /api and sign in again.")?;
            if (force_refresh && string(&current, "access_token") == previous)
                || expiry(&current) <= now() + 300.
            {
                let refresh = string(&current, "refresh_token");
                if refresh.is_empty() {
                    return Err("ChatGPT session expired. Sign in again from /api.".into());
                }
                let payload=(self.token_request)(map(json!({"client_id":OAUTH_CLIENT_ID,"grant_type":"refresh_token","refresh_token":refresh})),proxy.into()).await?;
                auth = _stored_tokens(&payload, Some(&current));
                self.save_chatgpt_auth(id, &auth)?;
            } else {
                auth = current;
            }
        }
        let access = string(&auth, "access_token");
        let mut account = string(&auth, "account_id");
        if account.is_empty() {
            account = _account_id(&[&access]);
        }
        Ok((access, account))
    }
    pub async fn login_chatgpt(
        &self,
        id: &str,
        open_browser: bool,
        timeout: f64,
        proxy: &str,
    ) -> AuthResult<String> {
        _stop_active_callback();
        let lock = CALLBACK_LOCK.lock().await;
        let (verifier, challenge) = _pkce();
        let state = random_urlsafe(32);
        let listener = TcpListener::bind(("127.0.0.1", OAUTH_CALLBACK_PORT))
            .await
            .map_err(|e| {
                format!("Cannot start OAuth callback on localhost:{OAUTH_CALLBACK_PORT}: {e}")
            })?;
        let redirect = format!("http://localhost:{OAUTH_CALLBACK_PORT}/auth/callback");
        let url = _authorize_url(&redirect, &challenge, &state);
        let (cancel, cancelled) = oneshot::channel();
        *ACTIVE_CALLBACK.lock() = Some(cancel);
        struct Callback;
        impl Drop for Callback {
            fn drop(&mut self) {
                ACTIVE_CALLBACK.lock().take();
            }
        }
        let guard = Callback;
        let code = tokio::select! {
            _ = cancelled => return Err("ChatGPT sign-in restarted".into()),
            false = open_url(&url), if open_browser => {
                return Err("Could not open the browser for ChatGPT sign-in".into());
            }
            result = tokio::time::timeout(duration(timeout), callback_server(&listener, &state)) => {
                result.map_err(|_| "ChatGPT sign-in timed out")??
            }
        };
        drop(guard);
        drop(listener);
        drop(lock);
        let data = map(
            json!({"grant_type":"authorization_code","code":code,"redirect_uri":redirect,"client_id":OAUTH_CLIENT_ID,"code_verifier":verifier}),
        );
        let payload = (self.token_request)(data, proxy.into()).await?;
        let auth = _stored_tokens(&payload, None);
        if !auth.get("refresh_token").is_some_and(truthy) {
            return Err("ChatGPT authentication did not return a refresh token".into());
        }
        if !auth.get("access_token").is_some_and(truthy) {
            return Err("ChatGPT authentication did not return an access token".into());
        }
        let _refresh = REFRESH_LOCK.lock().await;
        self.save_chatgpt_auth(id, &auth)?;
        Ok(url)
    }
}
pub fn load_chatgpt_auth(id: &str) -> AuthResult<Option<JsonMap>> {
    DEFAULT_AUTH.load_chatgpt_auth(id)
}
pub fn save_chatgpt_auth(id: &str, auth: &JsonMap) -> AuthResult<()> {
    DEFAULT_AUTH.save_chatgpt_auth(id, auth)
}
pub fn clear_chatgpt_auth(id: &str) -> AuthResult<bool> {
    DEFAULT_AUTH.clear_chatgpt_auth(id)
}
pub fn chatgpt_auth_status(id: &str) -> JsonMap {
    DEFAULT_AUTH.chatgpt_auth_status(id)
}
pub async fn get_chatgpt_access(
    id: &str,
    force: bool,
    proxy: &str,
) -> AuthResult<(String, String)> {
    DEFAULT_AUTH.get_chatgpt_access(id, force, proxy).await
}
pub async fn login_chatgpt(
    id: &str,
    browser: bool,
    timeout: f64,
    proxy: &str,
) -> AuthResult<String> {
    DEFAULT_AUTH
        .login_chatgpt(id, browser, timeout, proxy)
        .await
}
fn random_urlsafe(len: usize) -> String {
    let mut bytes = vec![0u8; len];
    rand::rng().fill_bytes(&mut bytes);
    URL_SAFE_NO_PAD.encode(bytes)
}
pub fn _pkce() -> (String, String) {
    let verifier = random_urlsafe(64);
    let challenge = URL_SAFE_NO_PAD.encode(Sha256::digest(verifier.as_bytes()));
    (verifier, challenge)
}
pub fn _authorize_url(redirect: &str, challenge: &str, state: &str) -> String {
    let mut url = Url::parse(&format!("{OAUTH_ISSUER}/oauth/authorize")).unwrap();
    url.query_pairs_mut().extend_pairs([
        ("response_type", "code"),
        ("client_id", OAUTH_CLIENT_ID),
        ("redirect_uri", redirect),
        ("scope", OAUTH_SCOPES),
        ("code_challenge", challenge),
        ("code_challenge_method", "S256"),
        ("id_token_add_organizations", "true"),
        ("codex_cli_simplified_flow", "true"),
        ("state", state),
        ("originator", "necli"),
    ]);
    url.into()
}
pub fn _stop_active_callback() {
    if let Some(tx) = ACTIVE_CALLBACK.lock().take() {
        let _ = tx.send(());
    }
}
async fn open_url(url: &str) -> bool {
    #[cfg(target_os = "macos")]
    let mut command = tokio::process::Command::new("open");
    #[cfg(windows)]
    let mut command = {
        let mut c = tokio::process::Command::new("rundll32");
        c.arg("url.dll,FileProtocolHandler");
        c
    };
    #[cfg(all(not(windows), not(target_os = "macos")))]
    let mut command = tokio::process::Command::new("xdg-open");
    command
        .arg(url)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .await
        .is_ok_and(|s| s.success())
}
async fn callback_server(listener: &TcpListener, expected_state: &str) -> AuthResult<String> {
    loop {
        let (socket, _) = listener.accept().await?;
        let mut reader = BufReader::new(socket);
        let mut line = String::new();
        if !matches!(tokio::time::timeout(duration(3.),reader.read_line(&mut line)).await,Ok(Ok(n))if n>0)
        {
            continue;
        }
        let mut parts = line.split_whitespace();
        if parts.next() != Some("GET") {
            continue;
        }
        let target = parts.next().unwrap_or_default();
        let Ok(url) = Url::parse(&format!("http://localhost{target}")) else {
            continue;
        };
        if url.path() != "/auth/callback" {
            let _ = reader
                .get_mut()
                .write_all(
                    b"HTTP/1.1 404 Not Found\r\nConnection: close\r\nContent-Length: 0\r\n\r\n",
                )
                .await;
            continue;
        }
        let param = |name: &str| {
            url.query_pairs()
                .find(|(k, v)| k == name && !v.is_empty())
                .map(|(_, v)| v.into_owned())
                .unwrap_or_default()
        };
        let state = param("state");
        let mut error = param("error_description");
        if error.is_empty() {
            error = param("error");
        }
        let code = param("code");
        let failure = "ChatGPT sign-in failed. Return to necli and try again.";
        let (status, message, result) =
            if !bool::from(state.as_bytes().ct_eq(expected_state.as_bytes())) {
                (
                    "400 Bad Request",
                    failure,
                    Err("OAuth state mismatch".into()),
                )
            } else if !error.is_empty() {
                (
                    "400 Bad Request",
                    "ChatGPT sign-in was not completed. You may close this tab.",
                    Err(error.into()),
                )
            } else if code.is_empty() {
                (
                    "400 Bad Request",
                    failure,
                    Err("Authorization callback did not contain a code".into()),
                )
            } else {
                (
                    "200 OK",
                    "ChatGPT sign-in complete. You can close this tab and return to necli.",
                    Ok(code),
                )
            };
        let body=format!("<!doctype html><meta charset='utf-8'><title>necli</title><body style='font-family:system-ui;padding:3rem'><h1>necli</h1><p>{message}</p></body>");
        let response=format!("HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",body.len());
        let _ = reader.get_mut().write_all(response.as_bytes()).await;
        return result;
    }
}
pub async fn _token_request(data: &JsonMap, proxy: &str) -> AuthResult<JsonMap> {
    let invalid = "Invalid proxy URL for ChatGPT authentication";
    let proxy = normalize_proxy_url(proxy).map_err(|_| invalid)?;
    let mut builder = reqwest::Client::builder()
        .no_proxy()
        .timeout(duration(30.))
        .redirect(reqwest::redirect::Policy::none());
    if !proxy.is_empty() {
        builder = builder.proxy(reqwest::Proxy::all(proxy).map_err(|_| invalid)?);
    }
    let transport =
        |e: reqwest::Error| ChatGPTAuthError(format!("ChatGPT authentication request failed: {e}"));
    let client = builder.build().map_err(transport)?;
    let response = client
        .post(format!("{OAUTH_ISSUER}/oauth/token"))
        .form(data)
        .send()
        .await
        .map_err(transport)?;
    let status = response.status().as_u16();
    let text = response.text().await.map_err(transport)?;
    let payload = serde_json::from_str::<Value>(&text);
    if status != 200 {
        let detail = match payload {
            Ok(v) => value_text(&or(&v["error_description"], or(&v["error"], text))),
            Err(_) => text,
        };
        return Err(format!("ChatGPT authentication failed ({status}): {detail}").into());
    }
    let payload = map(payload.map_err(|_| "ChatGPT authentication returned invalid JSON")?);
    if !truthy(&get(&payload, "access_token")) {
        return Err("ChatGPT authentication did not return an access token".into());
    }
    Ok(payload)
}
