//! Thread-safe lazy desktop adapter. Native I/O is deliberately kept behind
//! small backends so image matching and packet ordering need no live display.
use crate::core::{
    models::desktop::{DesktopOperationError as Error, DesktopScreenshot},
    ports::desktop::DesktopControl,
};
use image::{
    imageops::{resize, FilterType},
    RgbImage,
};
use std::{sync::Mutex, thread::sleep, time::Duration};
type Result<T> = std::result::Result<T, Error>;
fn err(e: impl std::fmt::Display) -> Error {
    Error(e.to_string())
}
fn alias(token: &str) -> String {
    match token.to_lowercase().as_str() {
        "alt" => "Alt_L",
        "altgr" => "ISO_Level3_Shift",
        "backspace" => "BackSpace",
        "capslock" => "Caps_Lock",
        "control" | "ctrl" => "Control_L",
        "del" | "delete" => "Delete",
        "down" => "Down",
        "end" => "End",
        "enter" | "return" => "Return",
        "esc" => "Escape",
        "home" => "Home",
        "ins" | "insert" => "Insert",
        "left" => "Left",
        "meta" | "super" | "win" => "Super_L",
        "pagedown" | "pgdn" => "Next",
        "pageup" | "pgup" => "Prior",
        "pause" => "Pause",
        "print" | "printscreen" => "Print",
        "right" => "Right",
        "shift" => "Shift_L",
        "space" => "space",
        "tab" => "Tab",
        "up" => "Up",
        key => {
            if key
                .strip_prefix('f')
                .and_then(|v| v.parse::<u8>().ok())
                .is_some_and(|n| (1..=24).contains(&n))
            {
                return key.to_uppercase();
            } else {
                token
            }
        }
    }
    .into()
}
fn function_index(key: &str) -> Option<u16> {
    key.strip_prefix(['F', 'f'])?
        .parse::<u16>()
        .ok()
        .filter(|n| (1..=24).contains(n))
}
fn largest_blob(mask: &[bool], w: usize, h: usize) -> Option<(usize, usize, usize, usize, usize)> {
    let mut visited = vec![false; mask.len()];
    let mut best = None;
    for y in 0..h {
        for x in 0..w {
            let index = y * w + x;
            if !mask[index] || visited[index] {
                continue;
            }
            let mut stack = vec![(x, y)];
            visited[index] = true;
            let (mut left, mut right, mut top, mut bottom, mut count) = (x, x, y, y, 0);
            while let Some((x, y)) = stack.pop() {
                count += 1;
                left = left.min(x);
                right = right.max(x);
                top = top.min(y);
                bottom = bottom.max(y);
                for nx in x.saturating_sub(1)..=(x + 1).min(w - 1) {
                    for ny in y.saturating_sub(1)..=(y + 1).min(h - 1) {
                        let i = ny * w + nx;
                        if mask[i] && !visited[i] {
                            visited[i] = true;
                            stack.push((nx, ny))
                        }
                    }
                }
            }
            if best.is_none_or(|(n, _, _, _, _)| count > n) {
                best = Some((count, left, top, right, bottom))
            }
        }
    }
    best
}
fn locate(original: &DesktopScreenshot, marked_png: &[u8]) -> Result<Option<(i64, i64)>> {
    let mut reference = image::load_from_memory(&original.png)
        .map_err(err)?
        .to_rgb8();
    let marked = image::load_from_memory(marked_png).map_err(err)?.to_rgb8();
    let (w, h) = marked.dimensions();
    if reference.dimensions() != (w, h) {
        reference = resize(&reference, w, h, FilterType::Lanczos3)
    }
    let (width, height) = (w as usize, h as usize);
    let (columns, rows) = ((width / 8).max(1), (height / 8).max(1));
    let mut mask = vec![false; columns * rows];
    // PIL BOX partitions source pixels at nearest rounded cell boundaries.
    let bound = |i: usize, n: usize, d: usize| (i * n + d / 2) / d;
    for y in 0..rows {
        for x in 0..columns {
            let x0 = bound(x, width, columns);
            let x1 = bound(x + 1, width, columns);
            let y0 = bound(y, height, rows);
            let y1 = bound(y + 1, height, rows);
            let mut count = 0usize;
            for py in y0..y1 {
                for px in x0..x1 {
                    let a = reference.get_pixel(px as u32, py as u32);
                    let b = marked.get_pixel(px as u32, py as u32);
                    if (0..3).any(|i| a[i].abs_diff(b[i]) > 60) {
                        count += 1
                    }
                }
            }
            let pixels = (x1 - x0) * (y1 - y0);
            mask[y * columns + x] =
                count * 255 + pixels / 2 > 80 * pixels + pixels.saturating_sub(1);
        }
    }
    let Some((count, left, top, right, bottom)) = largest_blob(&mask, columns, rows) else {
        return Ok(None);
    };
    if count as f64 > (columns * rows) as f64 * 0.3 {
        return Ok(None);
    }
    let x = ((left + right + 1) as f64 / 2. * original.width as f64 / columns as f64)
        .round_ties_even() as i64;
    let y = ((top + bottom + 1) as f64 / 2. * original.height as f64 / rows as f64)
        .round_ties_even() as i64;
    Ok(Some((x, y)))
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum WinPacket {
    Cursor(i32, i32),
    Mouse(u32),
    Keyboard { vk: u16, scan: u16, flags: u32 },
}
pub struct WindowsController {
    send: Box<dyn FnMut(WinPacket) -> Result<()> + Send>,
}
impl WindowsController {
    pub fn with_sender(send: impl FnMut(WinPacket) -> Result<()> + Send + 'static) -> Self {
        Self {
            send: Box::new(send),
        }
    }
    pub fn click(&mut self, x: i64, y: i64, button: i64) -> Result<()> {
        let (press, release) = match button {
            1 => (2, 4),
            2 => (32, 64),
            3 => (8, 16),
            _ => return Err(err(format!("unsupported mouse button: {button}"))),
        };
        (self.send)(WinPacket::Cursor(
            x.try_into().map_err(err)?,
            y.try_into().map_err(err)?,
        ))?;
        (self.send)(WinPacket::Mouse(press))?;
        (self.send)(WinPacket::Mouse(release))
    }
    fn key(token: &str) -> Result<u16> {
        let name = alias(token).to_lowercase();
        Ok(match name.as_str() {
            "alt_l" => 0x12,
            "control_l" => 0x11,
            "shift_l" => 0x10,
            "super_l" => 0x5b,
            "backspace" => 0x08,
            "caps_lock" => 0x14,
            "delete" => 0x2e,
            "down" => 0x28,
            "end" => 0x23,
            "return" => 0xd,
            "escape" => 0x1b,
            "home" => 0x24,
            "insert" => 0x2d,
            "left" => 0x25,
            "next" => 0x22,
            "prior" => 0x21,
            "pause" => 0x13,
            "print" => 0x2c,
            "right" => 0x27,
            "space" => 0x20,
            "tab" => 9,
            "up" => 0x26,
            _ if name.len() == 1 && name.as_bytes()[0].is_ascii_alphanumeric() => {
                name.as_bytes()[0].to_ascii_uppercase() as u16
            }
            _ => function_index(&name)
                .map(|n| n + 0x6f)
                .ok_or_else(|| err(format!("unknown Windows key: {token}")))?,
        })
    }
    pub fn press_keys(&mut self, tokens: &[&str]) -> Result<()> {
        let keys = tokens
            .iter()
            .map(|s| Self::key(s))
            .collect::<Result<Vec<_>>>()?;
        let mut pressed = vec![];
        let mut outcome = Ok(());
        for vk in keys {
            if let Err(e) = (self.send)(WinPacket::Keyboard {
                vk,
                scan: 0,
                flags: 0,
            }) {
                outcome = Err(e);
                break;
            }
            pressed.push(vk)
        }
        for vk in pressed.into_iter().rev() {
            let exit = (self.send)(WinPacket::Keyboard {
                vk,
                scan: 0,
                flags: 2,
            });
            outcome = outcome.and(exit);
        }
        outcome
    }
    pub fn type_text(&mut self, text: &str) -> Result<()> {
        for ch in text.chars() {
            match ch {
                '\n' => self.press_keys(&["enter"])?,
                '\t' => self.press_keys(&["tab"])?,
                _ => {
                    for &scan in ch.encode_utf16(&mut [0; 2]).iter() {
                        for flags in [4, 6] {
                            (self.send)(WinPacket::Keyboard { vk: 0, scan, flags })?
                        }
                    }
                    sleep(Duration::from_millis(8));
                }
            }
        }
        Ok(())
    }
}
pub trait XTestBackend: Send {
    fn mapping(&self) -> Result<Vec<(u8, Vec<u32>)>>;
    fn remap(&self, keycode: u8, columns: &[u32]) -> Result<()>;
    fn key(&self, keycode: u8, down: bool, delay_ms: u32) -> Result<()>;
    fn click(&self, x: i64, y: i64, button: i64) -> Result<()>;
    fn sync(&self) -> Result<()>;
}
pub struct XTestController {
    backend: Box<dyn XTestBackend>,
    free: Option<u8>,
}
pub fn keysym_for_char(c: char) -> u32 {
    match c as u32 {
        cp @ (0x20..=0x7e | 0xa0..=0xff) => cp,
        cp @ 0x100.. => 0x0100_0000 | cp,
        _ => 0,
    }
}
fn named_symbol(tok: &str) -> Result<u32> {
    let name = alias(tok);
    let symbol = match name.as_str() {
        "Alt_L" => 0xffe9,
        "ISO_Level3_Shift" => 0xfe03,
        "BackSpace" => 0xff08,
        "Caps_Lock" => 0xffe5,
        "Control_L" => 0xffe3,
        "Delete" => 0xffff,
        "Down" => 0xff54,
        "End" => 0xff57,
        "Return" => 0xff0d,
        "Escape" => 0xff1b,
        "Home" => 0xff50,
        "Insert" => 0xff63,
        "Left" => 0xff51,
        "Super_L" => 0xffeb,
        "Next" => 0xff56,
        "Prior" => 0xff55,
        "Pause" => 0xff13,
        "Print" => 0xff61,
        "Right" => 0xff53,
        "Shift_L" => 0xffe1,
        "space" => 0x20,
        "Tab" => 0xff09,
        "Up" => 0xff52,
        "Alt_R" => 0xffea,
        "Control_R" => 0xffe4,
        "Shift_R" => 0xffe2,
        "Super_R" => 0xffec,
        "Menu" => 0xff67,
        "plus" => 0x2b,
        "minus" => 0x2d,
        "equal" => 0x3d,
        "slash" => 0x2f,
        "backslash" => 0x5c,
        "comma" => 0x2c,
        "period" => 0x2e,
        "semicolon" => 0x3b,
        "apostrophe" => 0x27,
        "grave" => 0x60,
        "bracketleft" => 0x5b,
        "bracketright" => 0x5d,
        _ if name.chars().count() == 1 => keysym_for_char(name.chars().next().unwrap()),
        _ => function_index(&name)
            .map(|n| 0xffbd + n as u32)
            .unwrap_or(0),
    };
    if symbol == 0 {
        Err(err(format!("unknown key: {tok}")))
    } else {
        Ok(symbol)
    }
}
impl XTestController {
    pub fn with_backend(backend: impl XTestBackend + 'static) -> Self {
        Self {
            backend: Box::new(backend),
            free: None,
        }
    }
    pub fn click(&mut self, x: i64, y: i64, button: i64) -> Result<()> {
        self.backend.click(x, y, button)
    }
    fn chord(&self, keys: &[u8]) -> Result<()> {
        let mut pressed = Vec::new();
        let mut status = Ok(());
        for &key in keys {
            if let Err(e) = self.backend.key(key, true, 0) {
                status = Err(e);
                break;
            }
            pressed.push(key)
        }
        for key in pressed.into_iter().rev() {
            status = status.and(self.backend.key(key, false, 0));
        }
        status.and(self.backend.sync())
    }
    pub fn press_keys(&mut self, tokens: &[&str]) -> Result<()> {
        let mapping = self.backend.mapping()?;
        let mut keys = vec![];
        for token in tokens {
            let sym = named_symbol(token)?;
            let (key, _) = mapping
                .iter()
                .find(|(_, cols)| cols.contains(&sym))
                .ok_or_else(|| err(format!("key not mapped: {token}")))?;
            keys.push(*key);
        }
        self.chord(&keys)
    }
    fn press_char(&mut self, c: char) -> Result<()> {
        let sym = keysym_for_char(c);
        if sym == 0 {
            return Err(err(format!("unsupported character: U+{:04X}", c as u32)));
        }
        let keys = self.backend.mapping()?;
        if let Some((key, columns)) = keys.iter().find(|(_, cols)| cols.contains(&sym)) {
            if columns.first() == Some(&sym) {
                return self.chord(&[*key]);
            }
            if columns.get(1) == Some(&sym) {
                let shift = keys
                    .iter()
                    .find(|(_, cols)| cols.contains(&0xffe1))
                    .map(|p| p.0)
                    .ok_or_else(|| err("key not mapped: Shift_L"))?;
                return self.chord(&[shift, *key]);
            }
        }
        // The server's keyboard layout may have changed between characters.
        // Verify the cached slot is still unassigned before borrowing it.
        let vacant = |(k, cols): &&(u8, Vec<u32>)| *k != 0 && cols.iter().all(|v| *v == 0);
        let (key, old) = keys
            .iter()
            .filter(vacant)
            .find(|(k, _)| Some(*k) == self.free)
            .or_else(|| keys.iter().rev().find(vacant))
            .ok_or_else(|| err("no free keycode to remap"))?;
        self.free = Some(*key);
        let mut replacement = vec![0; old.len().max(1)];
        replacement[0] = sym;
        self.backend.remap(*key, &replacement)?;
        let result = (|| {
            self.backend.sync()?;
            self.backend.key(*key, true, 0)?;
            self.backend.key(*key, false, 30)?;
            self.backend.sync()
        })();
        let restore = self
            .backend
            .remap(*key, if old.is_empty() { &[0] } else { old })
            .and_then(|_| self.backend.sync());
        result.and(restore)
    }
    pub fn type_text(&mut self, text: &str) -> Result<()> {
        for c in text.chars() {
            match c {
                '\n' => self.press_keys(&["enter"])?,
                '\t' => self.press_keys(&["tab"])?,
                _ => {
                    self.press_char(c)?;
                    sleep(Duration::from_millis(8))
                }
            }
        }
        Ok(())
    }
}
#[cfg(target_os = "linux")]
mod native {
    use super::*;
    use x11rb::{
        connection::Connection,
        protocol::{
            xproto::{
                ConnectionExt as _, ImageFormat, ImageOrder, BUTTON_PRESS_EVENT,
                BUTTON_RELEASE_EVENT, KEY_PRESS_EVENT, KEY_RELEASE_EVENT, MOTION_NOTIFY_EVENT,
            },
            xtest::ConnectionExt as _,
        },
        rust_connection::RustConnection,
    };
    pub type Controller = XTestController;
    struct X11 {
        connection: RustConnection,
        screen: usize,
    }
    impl X11 {
        fn open() -> Result<Self> {
            let (connection, screen) =
                x11rb::connect(None).map_err(|_| err("cannot open the X display"))?;
            Ok(Self { connection, screen })
        }
        fn send(&self, ty: u8, detail: u8, time: u32, x: i16, y: i16) -> Result<()> {
            let root = if ty == MOTION_NOTIFY_EVENT {
                self.connection.setup().roots[self.screen].root
            } else {
                0
            };
            self.connection
                .xtest_fake_input(ty, detail, time, root, x, y, 0)
                .map_err(err)?
                .check()
                .map_err(err)
        }
    }
    pub fn open() -> Result<Controller> {
        let x = X11::open()?;
        x.connection
            .xtest_get_version(2, 2)
            .map_err(err)?
            .reply()
            .map_err(err)?;
        Ok(Controller::with_backend(x))
    }
    impl XTestBackend for X11 {
        fn mapping(&self) -> Result<Vec<(u8, Vec<u32>)>> {
            let s = self.connection.setup();
            let count = s
                .max_keycode
                .saturating_sub(s.min_keycode)
                .saturating_add(1);
            let map = self
                .connection
                .get_keyboard_mapping(s.min_keycode, count)
                .map_err(err)?
                .reply()
                .map_err(err)?;
            Ok(map
                .keysyms
                .chunks(usize::from(map.keysyms_per_keycode).max(1))
                .enumerate()
                .map(|(i, row)| (s.min_keycode + i as u8, row.to_vec()))
                .collect())
        }
        fn remap(&self, keycode: u8, columns: &[u32]) -> Result<()> {
            self.connection
                .change_keyboard_mapping(
                    1,
                    keycode,
                    columns.len().try_into().map_err(err)?,
                    columns,
                )
                .map_err(err)?
                .check()
                .map_err(err)
        }
        fn key(&self, keycode: u8, down: bool, delay_ms: u32) -> Result<()> {
            self.send(
                if down {
                    KEY_PRESS_EVENT
                } else {
                    KEY_RELEASE_EVENT
                },
                keycode,
                delay_ms,
                0,
                0,
            )
        }
        fn click(&self, x: i64, y: i64, button: i64) -> Result<()> {
            let button = button.try_into().map_err(err)?;
            self.send(
                MOTION_NOTIFY_EVENT,
                0,
                0,
                x.try_into().map_err(err)?,
                y.try_into().map_err(err)?,
            )?;
            self.sync()?;
            self.send(BUTTON_PRESS_EVENT, button, 0, 0, 0)?;
            self.send(BUTTON_RELEASE_EVENT, button, 0, 0, 0)?;
            self.sync()
        }
        fn sync(&self) -> Result<()> {
            self.connection
                .get_input_focus()
                .map_err(err)?
                .reply()
                .map_err(err)?;
            Ok(())
        }
    }
    pub fn capture() -> Result<RgbImage> {
        capture_region(None)
    }
    pub fn capture_region(region: Option<(i16, i16, u16, u16)>) -> Result<RgbImage> {
        let x = X11::open()?;
        let setup = x.connection.setup();
        let screen = &setup.roots[x.screen];
        let (left, top, w, h) =
            region.unwrap_or((0, 0, screen.width_in_pixels, screen.height_in_pixels));
        let raw = x
            .connection
            .get_image(
                ImageFormat::Z_PIXMAP,
                screen.root,
                left,
                top,
                w,
                h,
                u32::MAX,
            )
            .map_err(err)?
            .reply()
            .map_err(err)?;
        let fmt = setup
            .pixmap_formats
            .iter()
            .find(|f| f.depth == raw.depth)
            .ok_or_else(|| err("unknown X11 pixel format"))?;
        let visual = screen
            .allowed_depths
            .iter()
            .flat_map(|d| &d.visuals)
            .find(|v| v.visual_id == screen.root_visual)
            .ok_or_else(|| err("unknown X11 visual"))?;
        let bytes = usize::from(fmt.bits_per_pixel).div_ceil(8);
        if !(1..=4).contains(&bytes) {
            return Err(err("unsupported X11 pixel size"));
        }
        let pad = usize::from(fmt.scanline_pad).div_ceil(8).max(1);
        let stride = (w as usize * bytes).div_ceil(pad) * pad;
        if raw.data.len() < stride * h as usize {
            return Err(err("truncated X11 screenshot"));
        }
        let little = setup.image_byte_order == ImageOrder::LSB_FIRST;
        let channel = |pixel: u32, mask: u32| {
            if mask == 0 {
                return 0u8;
            }
            let shift = mask.trailing_zeros();
            ((((pixel & mask) >> shift) as u64 * 255) / (mask >> shift) as u64) as u8
        };
        Ok(RgbImage::from_fn(w.into(), h.into(), |x, y| {
            let start = y as usize * stride + x as usize * bytes;
            let mut pixel = 0u32;
            for i in 0..bytes {
                let b = raw.data[start + i];
                let shift = if little { i } else { bytes - 1 - i };
                pixel |= (b as u32) << (shift * 8)
            }
            image::Rgb([
                channel(pixel, visual.red_mask),
                channel(pixel, visual.green_mask),
                channel(pixel, visual.blue_mask),
            ])
        }))
    }
}
#[cfg(windows)]
#[allow(unsafe_code)]
mod native {
    use super::*;
    use std::{mem::size_of, ptr::null_mut};
    use windows_sys::Win32::{
        Graphics::Gdi::*,
        UI::{
            Input::KeyboardAndMouse::*,
            WindowsAndMessaging::{GetSystemMetrics, SetCursorPos, SM_CXSCREEN, SM_CYSCREEN},
        },
    };
    pub type Controller = WindowsController;
    pub fn open() -> Result<Controller> {
        Ok(Controller::with_sender(|packet| {
            let input = match packet {
                WinPacket::Cursor(x, y) => {
                    // SAFETY: no pointers are involved in SetCursorPos.
                    if unsafe { SetCursorPos(x, y) } == 0 {
                        return Err(err("Windows SetCursorPos failed"));
                    }
                    return Ok(());
                }
                WinPacket::Mouse(flags) => INPUT {
                    r#type: INPUT_MOUSE,
                    Anonymous: INPUT_0 {
                        mi: MOUSEINPUT {
                            dwFlags: flags,
                            ..Default::default()
                        },
                    },
                },
                WinPacket::Keyboard { vk, scan, flags } => INPUT {
                    r#type: INPUT_KEYBOARD,
                    Anonymous: INPUT_0 {
                        ki: KEYBDINPUT {
                            wVk: vk,
                            wScan: scan,
                            dwFlags: flags,
                            ..Default::default()
                        },
                    },
                },
            };
            // SAFETY: a single, correctly tagged native INPUT is passed by
            // reference for the duration of its synchronous SendInput call.
            if unsafe { SendInput(1, &input, size_of::<INPUT>() as i32) } != 1 {
                return Err(err("Windows SendInput failed"));
            }
            Ok(())
        }))
    }
    pub fn capture() -> Result<RgbImage> {
        // SAFETY: acquire all handles locally and release each on all exits.
        // GetDIBits writes only width * height pixels into the allocated BGRA
        // buffer. The bitmap is deselected before GetDIBits as required by GDI.
        unsafe {
            let (w, h) = (GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN));
            if w <= 0 || h <= 0 {
                return Err(err("invalid screen dimensions"));
            }
            let len = (w as usize)
                .checked_mul(h as usize)
                .and_then(|n| n.checked_mul(4))
                .ok_or_else(|| err("screenshot too large"))?;
            let mut data = vec![0u8; len];
            let screen = GetDC(null_mut());
            if screen.is_null() {
                return Err(err("GetDC failed"));
            }
            let dc = CreateCompatibleDC(screen);
            if dc.is_null() {
                ReleaseDC(null_mut(), screen);
                return Err(err("CreateCompatibleDC failed"));
            }
            let bitmap = CreateCompatibleBitmap(screen, w, h);
            if bitmap.is_null() {
                DeleteDC(dc);
                ReleaseDC(null_mut(), screen);
                return Err(err("CreateCompatibleBitmap failed"));
            }
            let prev = SelectObject(dc, bitmap);
            let ok = !prev.is_null() && BitBlt(dc, 0, 0, w, h, screen, 0, 0, SRCCOPY) != 0;
            if !prev.is_null() {
                SelectObject(dc, prev);
            }
            let mut info = BITMAPINFO::default();
            info.bmiHeader = BITMAPINFOHEADER {
                biSize: size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: w,
                biHeight: -h,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB,
                ..Default::default()
            };
            let done = ok
                && GetDIBits(
                    dc,
                    bitmap,
                    0,
                    h as u32,
                    data.as_mut_ptr().cast(),
                    &mut info,
                    DIB_RGB_COLORS,
                ) == h;
            DeleteObject(bitmap);
            DeleteDC(dc);
            ReleaseDC(null_mut(), screen);
            if !done {
                return Err(err("Windows screen capture failed"));
            }
            Ok(RgbImage::from_fn(w as u32, h as u32, |x, y| {
                let i = (y as usize * w as usize + x as usize) * 4;
                image::Rgb([data[i + 2], data[i + 1], data[i]])
            }))
        }
    }
}
#[cfg(not(any(windows, target_os = "linux")))]
mod native {
    use super::*;
    pub type Controller = XTestController;
    pub fn open() -> Result<Controller> {
        Err(err("X11 libraries unavailable"))
    }
    pub fn capture() -> Result<RgbImage> {
        #[cfg(target_os = "macos")]
        {
            let temp = tempfile::tempdir().map_err(err)?;
            let file = temp.path().join("capture.png");
            let result = std::process::Command::new("screencapture")
                .arg("-x")
                .arg(&file)
                .status()
                .map_err(err)?;
            if result.success() {
                return Ok(image::open(file).map_err(err)?.to_rgb8());
            }
        }
        Err(err("screen capture unavailable on this platform"))
    }
}
#[derive(Default)]
pub struct DesktopAdapter {
    controller: Mutex<Option<native::Controller>>,
}
impl DesktopAdapter {
    #[cfg(target_os = "linux")]
    pub fn capture_region(&self, left: i16, top: i16, width: u16, height: u16) -> Result<RgbImage> {
        native::capture_region(Some((left, top, width, height)))
    }
    pub fn new() -> Self {
        Self::default()
    }
    pub fn backend_name(&self) -> &'static str {
        if cfg!(windows) {
            "WindowsController"
        } else {
            "XTestController"
        }
    }
    fn with_controller<T>(
        &self,
        f: impl FnOnce(&mut native::Controller) -> Result<T>,
    ) -> Result<T> {
        let mut controller = self.controller.lock().map_err(err)?;
        if controller.is_none() {
            *controller = Some(native::open()?)
        }
        f(controller.as_mut().unwrap())
    }
}
impl DesktopControl for DesktopAdapter {
    fn capture(&self) -> Result<DesktopScreenshot> {
        let fail = |e: String| err(format!("screen capture failed: {e}"));
        let data = native::capture().map_err(|e| fail(e.to_string()))?;
        let (width, height) = data.dimensions();
        let mut out = std::io::Cursor::new(Vec::new());
        data.write_to(&mut out, image::ImageFormat::Png)
            .map_err(|e| fail(e.to_string()))?;
        Ok(DesktopScreenshot {
            png: out.into_inner(),
            width: width.into(),
            height: height.into(),
        })
    }
    fn locate_mark(
        &self,
        original: &DesktopScreenshot,
        marked_png: &[u8],
    ) -> Result<Option<(i64, i64)>> {
        locate(original, marked_png)
    }
    fn click(&self, x: i64, y: i64, button: i64) -> Result<()> {
        self.with_controller(|c| c.click(x, y, button))
    }
    fn press_keys(&self, text: &str) -> Result<()> {
        let tokens = text
            .split('+')
            .map(str::trim)
            .filter(|p| !p.is_empty())
            .collect::<Vec<_>>();
        if tokens.is_empty() {
            return Err(err("empty key combination"));
        }
        self.with_controller(|c| c.press_keys(&tokens))
    }
    fn type_text(&self, text: &str) -> Result<()> {
        self.with_controller(|c| c.type_text(text))
    }
    fn close(&self) -> Result<()> {
        self.controller.lock().map_err(err)?.take();
        Ok(())
    }
}
