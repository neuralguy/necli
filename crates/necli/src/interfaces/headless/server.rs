use super::command::{duration_seconds, max_tokens, ReasoningEffort};
use clap::Args;
use std::path::PathBuf;

#[derive(Args, Clone, Debug)]
pub struct ServeOptions {
    #[arg(
        long,
        default_value = "127.0.0.1",
        help = "Listening IPv4 address or hostname"
    )]
    pub host: String,
    #[arg(
        long,
        default_value_t = 8080,
        allow_negative_numbers = true,
        value_parser = listening_port,
        help = "Listening port, 0 chooses a free port"
    )]
    pub port: u16,
    #[arg(
        long,
        env = "NECLI_SERVE_TOKEN",
        default_value = "",
        hide_env_values = true,
        help = "Bearer token required outside loopback"
    )]
    pub token: String,
    #[arg(long, short, help = "Model id for server requests")]
    pub model: Option<String>,
    #[arg(long, short = 'A', help = "Configured API provider")]
    pub api: Option<String>,
    #[arg(
        long,
        conflicts_with = "api",
        help = "Transient OpenAI-compatible provider URL"
    )]
    pub base_url: Option<String>,
    #[arg(
        long = "key",
        env = "NECLI_API_KEY",
        default_value = "",
        hide_env_values = true,
        help = "Transient provider API key"
    )]
    pub api_key: String,
    #[arg(
        long,
        value_enum,
        ignore_case = true,
        help = "Reasoning effort for server requests"
    )]
    pub effort: Option<ReasoningEffort>,
    #[arg(
        long = "max_tokens",
        allow_negative_numbers = true,
        value_parser = max_tokens,
        help = "Maximum output tokens, 0 uses the provider default"
    )]
    pub max_tokens: Option<u64>,
    #[arg(long, short, default_value = ".", value_parser = directory, help = "Working directory for all requests")]
    pub workdir: PathBuf,
    #[arg(long, default_value = "300", allow_negative_numbers = true, value_parser = positive_timeout, help = "Per-run timeout in seconds")]
    pub timeout: f64,
    #[arg(long, help = "Allow all tools without confirmation")]
    pub allow_all: bool,
}

fn listening_port(s: &str) -> Result<u16, String> {
    let n = parse_decimal_integer(s)
        .ok_or_else(|| format!("{} is not a valid integer range.", string_repr(s)))?;
    n.as_u64()
        .and_then(|n| u16::try_from(n).ok())
        .ok_or_else(|| format!("{n} is not in the range 0<=x<=65535."))
}

fn positive_timeout(s: &str) -> Result<f64, String> {
    let t =
        parse_float(s).ok_or_else(|| format!("{} is not a valid float range.", string_repr(s)))?;
    if t <= 0.0 {
        return Err(format!("{} is not in the range x>0.", float_display(t)));
    }
    Ok(t)
}

fn directory(s: &str) -> Result<PathBuf, String> {
    let path = PathBuf::from(if s.is_empty() { "." } else { s });
    match path.canonicalize() {
        Ok(resolved) if resolved.is_dir() => Ok(resolved),
        Ok(_) => Err(format!("Directory {} is a file.", string_repr(s))),
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => {
            Err(format!("Directory {} is not readable.", string_repr(s)))
        }
        Err(_) => Err(format!("Directory {} does not exist.", string_repr(s))),
    }
}

pub enum ServeInvocation<'a> {
    Deferred(Box<dyn FnOnce() -> BoxFuture<'a, Result<(), String>> + 'a>),
    Start(Box<dyn FnOnce(ServeOptions) -> BoxFuture<'a, Result<(), String>> + 'a>),
}

impl ServeOptions {
    /// Preserve command validation before any runtime or provider composition.
    pub fn validate(&mut self) -> Result<(), String> {
        if self.api.as_deref().is_some_and(|s| !s.is_empty())
            && self.base_url.as_deref().is_some_and(|s| !s.is_empty())
        {
            return Err("--api and --base-url are mutually exclusive".into());
        }
        if self.base_url.as_deref().is_some_and(|url| !url.is_empty())
            && self
                .model
                .as_deref()
                .is_none_or(|model| model.trim().is_empty())
        {
            return Err("--model is required with --base-url".into());
        }
        self.token = self.token.trim().into();
        if !matches!(self.host.as_str(), "127.0.0.1" | "localhost") && self.token.is_empty() {
            return Err("--token or NECLI_SERVE_TOKEN is required outside loopback".into());
        }
        self.api_key = self.api_key.trim().into();
        Ok(())
    }
}

/// Validate command options before entering the composed server.
pub async fn serve_command(
    invocation: ServeInvocation<'_>,
    mut options: ServeOptions,
) -> Result<(), String> {
    options.validate()?;
    match invocation {
        ServeInvocation::Deferred(start) => start().await,
        ServeInvocation::Start(start) => start(options).await,
    }
}

use super::projection::HeadlessProjection;
use crate::core::{
    json_parser::{decode_error_text, loads_strict, parse_decimal_integer, parse_float},
    model_mapper::{json_dumps, string_repr},
    models::events::AgentEvent,
};
use futures::future::BoxFuture;
use serde_json::{json, Value};
use std::{
    future::Future,
    io,
    sync::{Arc, RwLock},
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::{TcpListener, TcpStream},
    sync::watch,
    task::JoinSet,
};

const REQUEST_LIMIT: usize = 1_048_576;
const LINE_LIMIT: usize = 65_536;
const HEADER_LIMIT: usize = 100;
const HTTP_TIMEOUT: Duration = Duration::from_secs(30);

#[derive(Clone, Debug)]
pub enum ServerError {
    Configuration(String),
    Execution(String),
    Disconnected,
}
impl std::fmt::Display for ServerError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Configuration(s) | Self::Execution(s) => out.write_str(s),
            Self::Disconnected => out.write_str("Client disconnected"),
        }
    }
}
impl std::error::Error for ServerError {}

pub trait ServerRun: Send {
    fn model_id(&self) -> &str;
    fn execute<'a>(
        &'a mut self,
        prompt: &'a str,
        events: &'a mut RunEvents<'_>,
    ) -> BoxFuture<'a, Result<String, ServerError>>;
    fn close(&mut self) -> BoxFuture<'_, Result<(), ServerError>>;
}

pub trait ServerFactory: Send + Sync + 'static {
    fn prepare(&self, options: &ServeOptions) -> Result<Box<dyn ServerRun>, ServerError>;
}
impl<F> ServerFactory for F
where
    F: Fn(&ServeOptions) -> Result<Box<dyn ServerRun>, ServerError> + Send + Sync + 'static,
{
    fn prepare(&self, options: &ServeOptions) -> Result<Box<dyn ServerRun>, ServerError> {
        self(options)
    }
}

pub struct RunEvents<'a> {
    stream: Option<&'a mut TcpStream>,
    projection: HeadlessProjection,
}

impl<'a> RunEvents<'a> {
    pub fn new(stream: Option<&'a mut TcpStream>) -> Self {
        Self {
            projection: HeadlessProjection::new(stream.is_some()),
            stream,
        }
    }
    pub fn projection(&self) -> &HeadlessProjection {
        &self.projection
    }
    pub(super) fn is_streaming(&self) -> bool {
        self.stream.is_some()
    }
    pub async fn chunk(&mut self, text: &str) -> Result<(), ServerError> {
        if let Some(stream) = self.stream.as_deref_mut() {
            write_event(stream, "chunk", &json!({"text":text}))
                .await
                .map_err(|_| ServerError::Disconnected)?;
        }
        Ok(())
    }
    pub async fn emit(&mut self, event: &AgentEvent) -> Result<(), ServerError> {
        self.projection.emit(event);
        if let Some(stream) = self.stream.as_deref_mut() {
            let event_and_data = match event {
                AgentEvent::ModelResponseReceived(_) => {
                    self.projection.responses.pop().map(|d| ("response", d))
                }
                AgentEvent::ToolFinished(_) => self.projection.tools.pop().map(|d| ("tool", d)),
                _ => None,
            };
            if let Some((name, data)) = event_and_data {
                write_event(stream, name, &Value::Object(data))
                    .await
                    .map_err(|_| ServerError::Disconnected)?;
            }
        }
        Ok(())
    }
}

/// A real HTTP listener with fresh application composition for each accepted run.
pub struct AgentHttpServer {
    options: RwLock<ServeOptions>,
    factory: Box<dyn ServerFactory>,
    stopping: watch::Sender<bool>,
}
impl AgentHttpServer {
    pub fn new(options: ServeOptions, factory: impl ServerFactory) -> Arc<Self> {
        let (stopping, _) = watch::channel(false);
        Arc::new(Self {
            options: RwLock::new(options),
            factory: Box::new(factory),
            stopping,
        })
    }

    pub fn set_options(&self, options: ServeOptions) {
        *self.options.write().expect("server options lock poisoned") = options;
    }

    pub fn cancel_runs(&self) {
        self.stopping.send_replace(true);
    }

    pub async fn bind(&self) -> io::Result<TcpListener> {
        let (host, port) = {
            let options = self.options.read().expect("server options lock poisoned");
            (options.host.clone(), options.port)
        };
        let addrs = tokio::net::lookup_host((host.as_str(), port))
            .await?
            .filter(|address| address.is_ipv4())
            .collect::<Vec<_>>();
        TcpListener::bind(addrs.as_slice()).await
    }

    pub async fn serve_until(
        self: Arc<Self>,
        listener: TcpListener,
        shutdown: impl Future<Output = ()>,
    ) -> io::Result<()> {
        tokio::pin!(shutdown);
        let mut tasks = JoinSet::new();
        let mut cancel = self.stopping.subscribe();
        let result = loop {
            tokio::select! {
                _=&mut shutdown=>break Ok(()),
                _=async { drop(cancel.wait_for(|stop|*stop).await); }=>break Ok(()),
                Some(_)=tasks.join_next(),if !tasks.is_empty()=>{},
                connection=listener.accept()=>{
                    match connection{
                        Ok((stream,_))=>{
                            let server=self.clone();
                            tasks.spawn(async move{server.handle_connection(stream).await});
                        },
                        Err(e)=>break Err(e),
                    }
                }
            }
        };
        self.cancel_runs();
        drop(listener);
        while tasks.join_next().await.is_some() {}
        result
    }

    async fn handle_connection(&self, stream: TcpStream) -> io::Result<()> {
        let mut reader = BufReader::new(stream);
        let mut cancel = self.stopping.subscribe();
        let request = tokio::select! {
            _=async { drop(cancel.wait_for(|stop|*stop).await); }=>return Ok(()),
            req=tokio::time::timeout(HTTP_TIMEOUT,read_request_headers(&mut reader))=>match req{
                Ok(Ok(req))=>req,
                Ok(Err((status,reason)))=>return write_json(reader.get_mut(),status,error_value(reason)).await,
                Err(_)=>return Ok(()),
            },
        };
        if request.method == "GET" {
            return if request.path == "/health" {
                write_json(reader.get_mut(), 200, json!({"ok":true})).await
            } else {
                write_json(reader.get_mut(), 404, error_value("Not found")).await
            };
        }
        if request.method != "POST" {
            return write_json(
                reader.get_mut(),
                501,
                error_value(format!("Unsupported method ({:?})", request.method)),
            )
            .await;
        }
        if request.path != "/run" {
            return write_json(reader.get_mut(), 404, error_value("Not found")).await;
        }
        let options = self
            .options
            .read()
            .expect("server options lock poisoned")
            .clone();
        if !options.token.is_empty() {
            let bearer = format!("Bearer {}", options.token);
            let given = request.header("Authorization").unwrap_or("");
            if given.as_bytes().ct_eq(bearer.as_bytes()).unwrap_u8() != 1 {
                return write_json(reader.get_mut(), 401, error_value("Unauthorized")).await;
            }
        }
        let (prompt, streaming) = tokio::select! {
            _=async { drop(cancel.wait_for(|stop|*stop).await); }=>return write_json(reader.get_mut(),503,error_value("Server shutting down")).await,
            read=tokio::time::timeout(HTTP_TIMEOUT,read_payload(&mut reader,&request))=>match read{
                Ok(Ok(v))=>v,
                Ok(Err((status,reason)))=>return write_json(reader.get_mut(),status,error_value(reason)).await,
                Err(_)=>return Ok(()),
            },
        };
        let mut run = match self.factory.prepare(&options) {
            Ok(run) => run,
            Err(ServerError::Configuration(s)) => {
                return write_json(reader.get_mut(), 400, error_value(s)).await
            }
            Err(ServerError::Disconnected) => return Ok(()),
            Err(error) => {
                return write_json(reader.get_mut(), 500, error_value(error.to_string())).await
            }
        };
        if streaming {
            let header="HTTP/1.0 200 OK\r\nConnection: close\r\nContent-Type: text/event-stream; charset=utf-8\r\nCache-Control: no-cache\r\nX-Accel-Buffering: no\r\n\r\n";
            if let Err(error) = reader.get_mut().write_all(header.as_bytes()).await {
                let _ = run.close().await;
                return Err(error);
            }
        }
        let mut events = RunEvents::new(streaming.then(|| reader.get_mut()));
        let start = Instant::now();
        let model = run.model_id().to_owned();
        let timeout = async {
            if options.timeout.is_infinite() && options.timeout.is_sign_positive() {
                std::future::pending::<()>().await;
            } else {
                tokio::time::sleep(
                    Duration::try_from_secs_f64(options.timeout).unwrap_or_default(),
                )
                .await;
            }
        };
        let response = tokio::select! {
            biased;
            _=async { drop(cancel.wait_for(|stop|*stop).await); }=>Err((503,error_value("Server shutting down"))),
            result=run.execute(&prompt,&mut events)=>match result{
                Ok(text)=>Ok(text),
                Err(ServerError::Disconnected)=>Err((0,Value::Null)),
                Err(error)=>Err((500,error_value(error.to_string()))),
            },
            _=timeout=>Err((504,error_value(format!("timeout {}s exceeded",float_display(options.timeout))))),
        };
        let close = run.close().await;
        let (status, result) = match (response, close) {
            (Err((0, _)), _) => return Ok(()),
            (_, Err(ServerError::Disconnected)) => return Ok(()),
            (_, Err(error)) => (500, error_value(error.to_string())),
            (Err((status, r)), _) => (status, r),
            (Ok(text), _) => (
                200,
                json!({"ok":true,"text":text,"model":model,"workdir":options.workdir,
                    "stats":{
                        "duration_sec":duration_seconds(start.elapsed().as_secs_f64()),
                        "model_calls":events.projection.model_calls,"tool_calls":events.projection.tool_calls,
                        "input_tokens":events.projection.input_tokens-events.projection.cache_read_tokens,
                        "cache_read_tokens":events.projection.cache_read_tokens,"output_tokens":events.projection.output_tokens,
                    }
                }),
            ),
        };
        if let Some(socket) = events.stream {
            write_event(
                socket,
                if status == 200 { "result" } else { "error" },
                &result,
            )
            .await
        } else {
            write_json(reader.get_mut(), status, result).await
        }
    }
}

pub async fn serve(options: ServeOptions, factory: impl ServerFactory) -> io::Result<()> {
    let host = options.host.clone();
    let server = AgentHttpServer::new(options, factory);
    let listener = server.bind().await?;
    println!("Serving on http://{host}:{}", listener.local_addr()?.port());
    server
        .serve_until(listener, async {
            if tokio::signal::ctrl_c().await.is_ok() {
                eprintln!("Stopping server");
            }
        })
        .await
}

struct RequestHeader {
    method: String,
    path: String,
    headers: Vec<(String, String)>,
}
impl RequestHeader {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }
}

async fn read_line_bounded(reader: &mut BufReader<TcpStream>) -> Result<String, (u16, String)> {
    let mut buf = Vec::new();
    (&mut *reader)
        .take((LINE_LIMIT + 1) as u64)
        .read_until(b'\n', &mut buf)
        .await
        .map_err(|e| (400, e.to_string()))?;
    if buf.len() > LINE_LIMIT {
        return Err((431, "Line too long".into()));
    }
    Ok(String::from_utf8_lossy(&buf)
        .trim_end_matches(['\r', '\n'])
        .into())
}
async fn read_request_headers(
    reader: &mut BufReader<TcpStream>,
) -> Result<RequestHeader, (u16, String)> {
    let line = read_line_bounded(reader).await?;
    let mut fields = line.split_whitespace();
    let method = fields
        .next()
        .ok_or((400, "Missing request method".into()))?
        .to_owned();
    let path = fields
        .next()
        .ok_or((400, "Missing request path".into()))?
        .to_owned();
    if fields
        .next()
        .is_none_or(|v| !matches!(v, "HTTP/1.0" | "HTTP/1.1"))
        || fields.next().is_some()
    {
        return Err((400, "Invalid HTTP request line".into()));
    }
    let mut headers: Vec<(String, String)> = Vec::new();
    let mut line_count = 0;
    loop {
        let line = read_line_bounded(reader).await?;
        line_count += 1;
        if line_count > HEADER_LIMIT {
            return Err((431, "Too many headers".into()));
        }
        if line.is_empty() {
            break;
        }
        if matches!(line.as_bytes()[0], b' ' | b'\t') {
            let (_, value) = headers
                .last_mut()
                .ok_or((400, "Invalid HTTP header".into()))?;
            value.push(' ');
            value.push_str(line.trim());
            continue;
        }
        if headers.len() >= HEADER_LIMIT {
            return Err((431, "Too many headers".into()));
        }
        let (name, value) = line
            .split_once(':')
            .ok_or((400, "Invalid HTTP header".into()))?;
        headers.push((name.into(), value.trim().into()));
    }
    Ok(RequestHeader {
        method,
        path,
        headers,
    })
}
async fn read_payload(
    reader: &mut BufReader<TcpStream>,
    request: &RequestHeader,
) -> Result<(String, bool), (u16, String)> {
    if request.header("Transfer-Encoding").is_some() {
        return Err((400, "Transfer-Encoding is unsupported".into()));
    }
    if request
        .header("Content-Type")
        .map(|v| v.split_once(';').map_or(v, |(a, _)| a))
        .is_none_or(|s| !s.trim().eq_ignore_ascii_case("application/json"))
    {
        return Err((415, "Content-Type must be application/json".into()));
    }
    let length = request
        .header("Content-Length")
        .and_then(|v| v.parse::<i128>().ok())
        .ok_or((411, "Content-Length is required".into()))?;
    if !(0..=REQUEST_LIMIT as i128).contains(&length) {
        return Err((
            413,
            format!("Request body must not exceed {REQUEST_LIMIT} bytes"),
        ));
    }
    let mut body = vec![0; length as usize];
    reader
        .read_exact(&mut body)
        .await
        .map_err(|_| (400, "Invalid JSON body: Incomplete request body".into()))?;
    let payload: Value =
        parse_json_body(&body).map_err(|e| (400, format!("Invalid JSON body: {e}")))?;
    let payload = payload
        .as_object()
        .filter(|o| o.keys().all(|k| matches!(k.as_str(), "prompt" | "stream")))
        .ok_or((
            400,
            "Expected an object with prompt and optional stream".into(),
        ))?;
    let invalid = || {
        (
            400,
            "prompt must be a non-empty string and stream must be a boolean".into(),
        )
    };
    let p = payload
        .get("prompt")
        .and_then(Value::as_str)
        .map(crate::interfaces::shared::formatting::trim_whitespace)
        .filter(|s| !s.is_empty())
        .ok_or_else(invalid)?;
    let stream = match payload.get("stream") {
        None => false,
        Some(v) => v.as_bool().ok_or_else(invalid)?,
    };
    Ok((p.into(), stream))
}

fn parse_json_text(text: &str) -> Result<Value, String> {
    loads_strict(text).map_err(|error| decode_error_text(text, &error))
}

fn parse_json_utf8(body: &[u8]) -> Result<Value, String> {
    let text = std::str::from_utf8(body).map_err(|e| {
        let start = e.valid_up_to();
        let size = e.error_len().unwrap_or(body.len() - start);
        let reason = if e.error_len().is_none() {
            "unexpected end of data"
        } else if (0xc2..=0xf4).contains(&body[start]) {
            "invalid continuation byte"
        } else {
            "invalid start byte"
        };
        if size == 1 {
            format!(
                "'utf-8' codec can't decode byte 0x{:02x} in position {start}: {reason}",
                body[start]
            )
        } else {
            format!(
                "'utf-8' codec can't decode bytes in position {start}-{}: {reason}",
                start + size - 1
            )
        }
    })?;
    parse_json_text(text)
}

fn parse_json_body(body: &[u8]) -> Result<Value, String> {
    // Detect JSON byte encodings, including special handling of 2- and
    // 3-byte payloads. Count BOM bytes for UTF-16/32, but not UTF-8-sig.
    let (data, width, little) = match body {
        [0x00, 0x00, 0xfe, 0xff, tail @ ..] => (tail, 4, false),
        [0xff, 0xfe, 0x00, 0x00, tail @ ..] => (tail, 4, true),
        [0xfe, 0xff, tail @ ..] => (tail, 2, false),
        [0xff, 0xfe, tail @ ..] => (tail, 2, true),
        [0xef, 0xbb, 0xbf, tail @ ..] => return parse_json_utf8(tail),
        [0, 0, _, _, ..] => (body, 4, false),
        [0, _, _, _, ..] | [0, _] => (body, 2, false),
        [_, 0, 0, 0, ..] => (body, 4, true),
        [_, 0, _, _, ..] | [_, 0] => (body, 2, true),
        _ => return parse_json_utf8(body),
    };
    let decode_error = |byte: usize, len: usize, reason: &str| {
        let start = body.len() - data.len() + byte;
        let endian = if little { "le" } else { "be" };
        let prefix = format!("'utf-{}-{endian}' codec can't decode", width * 8);
        if len == 1 {
            format!(
                "{prefix} byte 0x{:02x} in position {start}: {reason}",
                body[start]
            )
        } else {
            format!(
                "{prefix} bytes in position {start}-{}: {reason}",
                start + len - 1
            )
        }
    };
    let text = if width == 2 {
        let units = data.chunks_exact(2).map(|s| {
            let b = [s[0], s[1]];
            if little {
                u16::from_le_bytes(b)
            } else {
                u16::from_be_bytes(b)
            }
        });
        char::decode_utf16(units)
            .collect::<Result<String, _>>()
            .map_err(|e| e.to_string())?
    } else {
        data.chunks_exact(4)
            .enumerate()
            .map(|(i, s)| {
                let b = [s[0], s[1], s[2], s[3]];
                let code = if little {
                    u32::from_le_bytes(b)
                } else {
                    u32::from_be_bytes(b)
                };
                char::from_u32(code)
                    .ok_or_else(|| decode_error(4 * i, 4, "code point not in range(0x110000)"))
            })
            .collect::<Result<String, _>>()?
    };
    let remaining = data.len() % width;
    if remaining != 0 {
        return Err(decode_error(
            data.len() - remaining,
            remaining,
            "truncated data",
        ));
    }
    parse_json_text(&text)
}

fn error_value(reason: impl Into<String>) -> Value {
    json!({"ok":false,"error":reason.into()})
}

pub(super) fn float_display(n: f64) -> String {
    if n.is_nan() {
        return "nan".into();
    }
    if n.is_infinite() {
        return n.to_string();
    }
    crate::core::model_mapper::float_text(n)
}

async fn write_json(stream: &mut TcpStream, status: u16, result: Value) -> io::Result<()> {
    let reason = match status {
        200 => "OK",
        400 => "Bad Request",
        401 => "Unauthorized",
        404 => "Not Found",
        411 => "Length Required",
        413 => "Request Entity Too Large",
        415 => "Unsupported Media Type",
        431 => "Request Header Fields Too Large",
        500 => "Internal Server Error",
        501 => "Not Implemented",
        503 => "Service Unavailable",
        504 => "Gateway Timeout",
        _ => "Unknown",
    };
    let body = json_dumps(&result, false);
    let header=format!("HTTP/1.0 {status} {reason}\r\nConnection: close\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {}\r\n\r\n",body.len());
    stream.write_all(header.as_bytes()).await?;
    stream.write_all(body.as_bytes()).await?;
    stream.flush().await
}

async fn write_event(stream: &mut TcpStream, event: &str, data: &Value) -> io::Result<()> {
    stream
        .write_all(format!("event: {event}\ndata: {}\n\n", json_dumps(data, false)).as_bytes())
        .await?;
    stream.flush().await
}

#[cfg(test)]
mod parity_tests {
    use super::*;
    #[test]
    fn click_server_validation_preserves_range_messages() {
        assert_eq!(listening_port(" 6_5_5_3_5 "), Ok(65535));
        assert_eq!(
            listening_port("65536").unwrap_err(),
            "65536 is not in the range 0<=x<=65535."
        );
        assert_eq!(
            positive_timeout("-1").unwrap_err(),
            "-1.0 is not in the range x>0."
        );
        assert_eq!(
            positive_timeout("abc").unwrap_err(),
            "'abc' is not a valid float range."
        );
        assert_eq!(
            directory("").unwrap(),
            std::env::current_dir().unwrap().canonicalize().unwrap()
        );
        assert_eq!(float_display(1e-5), "1e-05");
        assert_eq!(float_display(1.0), "1.0");
    }
    #[test]
    fn byte_errors_include_bom_and_truncated_range() {
        assert_eq!(
            parse_json_body(b"\xff\xfe{").unwrap_err(),
            "'utf-16-le' codec can't decode byte 0x7b in position 2: truncated data"
        );
        assert_eq!(
            parse_json_body(b"\0\0\xfe\xff\x01\x01\x01").unwrap_err(),
            "'utf-32-be' codec can't decode bytes in position 4-6: truncated data"
        );
        assert_eq!(parse_json_body(b"\xff\xfe\0\0\0\0\x11\0").unwrap_err(), "'utf-32-le' codec can't decode bytes in position 4-7: code point not in range(0x110000)");
        assert_eq!(
            parse_json_body(b"{\0x").unwrap_err(),
            "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)"
        );
    }
    #[test]
    fn request_errors_use_unicode_character_offsets_for_all_encodings() {
        let invalid = "{\"я\": }";
        let expected = "Expecting value: line 1 column 7 (char 6)";
        assert_eq!(parse_json_body(invalid.as_bytes()).unwrap_err(), expected);
        let mut utf16 = vec![0xff, 0xfe];
        utf16.extend(invalid.encode_utf16().flat_map(u16::to_le_bytes));
        assert_eq!(parse_json_body(&utf16).unwrap_err(), expected);
        let utf32 = invalid
            .chars()
            .flat_map(|c| (c as u32).to_be_bytes())
            .collect::<Vec<_>>();
        assert_eq!(parse_json_body(&utf32).unwrap_err(), expected);
        assert_eq!(
            parse_json_body(&[0xff]).unwrap_err(),
            "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"
        );
        assert_eq!(
            parse_json_body(b"\xef\xbb\xbf{\"prompt\":\"abc\"}").unwrap(),
            json!({"prompt":"abc"})
        );
    }
}
