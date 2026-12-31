//! Optional interactive controls; the standalone bot does not install a desktop.
use super::{
    bridge::TelegramBridge,
    input::{ask_value, AskOptions, InputAction},
    keyboards::{build_control_keyboard, build_main_keyboard, control_aliases},
    menu_state::TelegramMenuState,
    view_helpers::escape_html,
};
use crate::core::{
    models::desktop::{DesktopOperationError, DesktopScreenshot},
    ports::desktop::DesktopControl,
};
use serde_json::Value;
use std::{
    path::Path,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::{sync::Mutex, time::sleep};
const MARK_STALE_SECONDS: u64 = 300;
pub const TYPE_CHAR_DELAY: f64 = 0.008;
pub struct PendingMark {
    pub button: i64,
    pub screenshot: DesktopScreenshot,
    pub armed_at: Instant,
    pub second_click_delay: Option<Duration>,
}
pub fn _is_key_combination(text: &str) -> bool {
    text.contains('+')
        && text
            .split('+')
            .map(str::trim)
            .all(|s| !s.is_empty() && s.len() <= 12 && s.bytes().all(|b| b.is_ascii_alphanumeric()))
}
#[derive(Default)]
struct State {
    pending: Option<PendingMark>,
    screen: Option<i64>,
    open: bool,
    thread: Option<i64>,
}
pub struct TelegramRemoteControl {
    pub bridge: TelegramBridge,
    pub menu: TelegramMenuState,
    pub desktop: Arc<dyn DesktopControl>,
    state: Mutex<State>,
}
type Response<T = ()> = Result<T, String>;
impl TelegramRemoteControl {
    pub fn new(
        bridge: TelegramBridge,
        menu: TelegramMenuState,
        desktop: Arc<dyn DesktopControl>,
    ) -> Self {
        Self {
            bridge,
            menu,
            desktop,
            state: Default::default(),
        }
    }
    pub async fn close(&self) {
        *self.state.lock().await = Default::default()
    }
    fn _select_thread(&self, d: &mut State) {
        if self.bridge.topics().is_some() {
            let thread = self.bridge.reply_thread();
            if thread != d.thread {
                *d = State {
                    thread,
                    ..Default::default()
                }
            }
        }
    }
    pub fn register(self: &Arc<Self>) {
        for cmd in [
            "/control",
            "/screen",
            "/lclick",
            "/lclick2",
            "/rclick",
            "/type",
            "/control_back",
        ] {
            let weak = Arc::downgrade(self);
            self.bridge.register_command(
                cmd,
                Arc::new(move |arg, message| {
                    let control = weak.upgrade();
                    Box::pin(async move {
                        let Some(control) = control else {
                            return Ok(());
                        };
                        control.command(cmd, &arg, message.as_ref()).await
                    })
                }),
            );
        }
        self.bridge.register_button_aliases(&control_aliases());
        let weak = Arc::downgrade(self);
        self.bridge.register_photo_handler(Arc::new(move |path| {
            let owner = weak.upgrade();
            Box::pin(async move {
                let Some(owner) = owner else { return Ok(false) };
                owner.on_photo(&path).await
            })
        }))
    }
    async fn operation<T: Send + 'static>(
        &self,
        f: impl FnOnce(&dyn DesktopControl) -> Result<T, DesktopOperationError> + Send + 'static,
    ) -> Response<T> {
        let desktop = self.desktop.clone();
        tokio::task::spawn_blocking(move || f(&*desktop))
            .await
            .map_err(|e| e.to_string())?
            .map_err(|e| e.to_string())
    }
    async fn _send_error(&self, error: &str) {
        self.bridge
            .say(&format!(
                "❌ <i>{}: {}</i>",
                self.bridge.t("tgm.rc_error"),
                escape_html(error)
            ))
            .await;
    }
    async fn _show_screen(
        &self,
        d: &mut State,
        image: &DesktopScreenshot,
        caption: &str,
    ) -> Response {
        let id = self
            .bridge
            .send_photo(image.png.clone(), caption, d.screen)
            .await
            .ok_or("screen photo could not be sent")?;
        d.screen = Some(id);
        Ok(())
    }
    async fn _send_screen(&self, d: &mut State) -> Response {
        let image = self.operation(|screen| screen.capture()).await?;
        self._show_screen(d, &image, "").await
    }
    async fn _begin_click(
        &self,
        d: &mut State,
        button: i64,
        second_click_delay: Option<Duration>,
    ) -> Response {
        let screenshot = self.operation(|screen| screen.capture()).await?;
        self._show_screen(d, &screenshot, &self.bridge.t("tgm.rc_mark_point"))
            .await?;
        d.pending = Some(PendingMark {
            button,
            screenshot,
            armed_at: Instant::now(),
            second_click_delay,
        });
        Ok(())
    }
    async fn command(&self, cmd: &str, arg: &str, message: Option<&Value>) -> Response {
        if let Some(id) = message.and_then(|m| m["message_id"].as_i64()) {
            self.bridge.delete_message(id).await
        }
        let mut d = self.state.lock().await;
        self._select_thread(&mut d);
        d.pending = None;
        let result = match cmd {
            "/control_back" => {
                if let Some(id) = d.screen {
                    self.bridge.delete_message(id).await
                }
                *d = Default::default();
                let markup = build_main_keyboard(
                    &self.bridge.localization(),
                    true,
                    self.bridge.topics().is_some(),
                );
                self.bridge
                    .send_immediate(
                        &format!("<i>{}</i>", self.bridge.t("tgm.rc_back")),
                        markup,
                        true,
                    )
                    .await?;
                Ok(())
            }
            "/control" | "/screen" => {
                if cmd == "/control" && !d.open {
                    let markup = build_control_keyboard(
                        &self.bridge.localization(),
                        self.bridge.topics().is_some(),
                    );
                    let text = format!(
                        "<b>{}</b>\n\n{}",
                        self.bridge.t("tgm.ctrl_title"),
                        self.bridge.t("tgm.ctrl_hint")
                    );
                    d.open = self
                        .bridge
                        .send_immediate(&text, markup, true)
                        .await?
                        .is_some()
                }
                self._send_screen(&mut d).await
            }
            "/type" => {
                drop(d);
                let text = if !arg.trim().is_empty() {
                    arg.trim().into()
                } else {
                    let value = ask_value(
                        &self.bridge.t("tgm.rc_type_prompt"),
                        &self.bridge,
                        &self.menu,
                        &self.bridge.localization(),
                        AskOptions {
                            delete_reply: true,
                            ..Default::default()
                        },
                    )
                    .await?;
                    let Some(InputAction::Text(text)) = value else {
                        return Ok(());
                    };
                    text
                };
                let mut d = self.state.lock().await;
                self._select_thread(&mut d);
                d.pending = None;
                match self
                    .operation(move |desktop| {
                        if _is_key_combination(&text) {
                            desktop.press_keys(&text)
                        } else {
                            desktop.type_text(&text)
                        }
                    })
                    .await
                {
                    Ok(()) => self._send_screen(&mut d).await,
                    other => other,
                }
            }
            "/lclick" | "/lclick2" | "/rclick" => {
                self._begin_click(
                    &mut d,
                    if cmd == "/rclick" { 3 } else { 1 },
                    (cmd == "/lclick2").then_some(Duration::from_millis(500)),
                )
                .await
            }
            _ => return Err("Unknown desktop action".into()),
        };
        if let Err(error) = result {
            self._send_error(&error).await
        }
        Ok(())
    }
    pub async fn on_photo(&self, path: &Path) -> Response<bool> {
        let mut d = self.state.lock().await;
        if self.bridge.topics().is_some() && d.thread != self.bridge.reply_thread() {
            return Ok(false);
        }
        let Some(pending) = d.pending.take() else {
            return Ok(false);
        };
        if pending.armed_at.elapsed() > Duration::from_secs(MARK_STALE_SECONDS) {
            self.bridge
                .say(&format!("<i>{}</i>", self.bridge.t("tgm.rc_stale")))
                .await;
            return Ok(true);
        }
        let path = path.to_owned();
        let data = tokio::task::spawn_blocking(move || std::fs::read(path))
            .await
            .map_err(|e| e.to_string())?
            .map_err(|e| e.to_string())?;
        let image = pending.screenshot.clone();
        let (x, y) = match self
            .operation(move |desktop| desktop.locate_mark(&image, &data))
            .await
        {
            Ok(Some(point)) => point,
            Ok(None) => {
                d.pending = Some(pending);
                self.bridge
                    .say(&format!(
                        "<i>{}</i>",
                        self.bridge.t("tgm.rc_point_not_found")
                    ))
                    .await;
                return Ok(true);
            }
            Err(error) => {
                self._send_error(&error).await;
                return Ok(true);
            }
        };
        let result = async {
            let button = pending.button;
            self.operation(move |desktop| desktop.click(x, y, button))
                .await?;
            if let Some(delay) = pending.second_click_delay {
                sleep(delay).await;
                self.operation(move |desktop| desktop.click(x, y, button))
                    .await?;
            }
            sleep(Duration::from_secs(3)).await;
            self._send_screen(&mut d).await
        }
        .await;
        if let Err(e) = result {
            self._send_error(&e).await
        }
        Ok(true)
    }
}
