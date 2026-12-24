//! Terminal appearance, inherited themes and comment-preserving TOML writes.
use super::{
    super::persistence::{
        atomic::{atomic_write_text, lock_file},
        settings_store::{expanduser, resolve_non_strict, FileStamp},
    },
    paths::resource_path,
};
use crate::core::{
    model_mapper::truthy, models::primitives::JsonMap, ports::settings::SettingsPort,
};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::Arc,
};
use toml_edit::{DocumentMut, Item, Table, Value as TomlValue};
use unicode_width::UnicodeWidthStr;

fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}

pub fn _merge(base: &JsonMap, overrides: &JsonMap) -> JsonMap {
    let mut result = base.clone();
    for (key, value) in overrides {
        if key == "extend" {
            continue;
        }
        let merged = match (result.get(key), value) {
            (Some(Value::Object(b)), Value::Object(v)) => Value::Object(_merge(b, v)),
            _ => value.clone(),
        };
        result.insert(key.clone(), merged);
    }
    result
}

pub fn _value<'a>(data: &'a JsonMap, key: &str) -> Option<&'a Value> {
    let mut parts = key.split('.');
    let mut current = data.get(parts.next()?)?;
    for part in parts {
        current = current.as_object()?.get(part)?;
    }
    Some(current)
}

fn _resolve_color_roles(document: &mut JsonMap) -> Result<(), String> {
    let colors = document
        .get("colors")
        .and_then(Value::as_object)
        .ok_or("Missing colors")?
        .clone();
    for name in [
        "styles",
        "markdown_styles",
        "terminal_styles",
        "syntax.tokens",
    ] {
        let section = if name == "syntax.tokens" {
            document.get_mut("syntax").and_then(|s| s.get_mut("tokens"))
        } else {
            document.get_mut(name)
        };
        for value in section
            .and_then(Value::as_object_mut)
            .ok_or_else(|| format!("Missing {name}"))?
            .values_mut()
        {
            let mut s = value.as_str().ok_or("Expected a style")?.to_owned();
            for (role, color) in &colors {
                let pattern = format!("{{{role}}}");
                if s.contains(&pattern) {
                    s = s.replace(&pattern, color.as_str().ok_or("Invalid color")?);
                }
            }
            *value = Value::String(s);
        }
    }
    for key in ["background", "highlight"] {
        let target = document
            .get_mut("syntax")
            .and_then(|s| s.get_mut(key))
            .ok_or_else(|| format!("Missing syntax.{key}"))?;
        if let Some(color) = target
            .as_str()
            .and_then(|s| s.strip_prefix('{')?.strip_suffix('}'))
            .and_then(|role| colors.get(role))
        {
            *target = color.clone();
        }
    }
    Ok(())
}

// Public Rich color names refer to xterm palette indices. Color parsing here
// is independent of the UI renderer.
const ANSI_NAMES: &[(&str, u8)] = &[
    ("aquamarine1", 122),
    ("aquamarine3", 79),
    ("black", 0),
    ("blue", 4),
    ("blue1", 21),
    ("blue3", 20),
    ("blue_violet", 57),
    ("bright_black", 8),
    ("bright_blue", 12),
    ("bright_cyan", 14),
    ("bright_green", 10),
    ("bright_magenta", 13),
    ("bright_red", 9),
    ("bright_white", 15),
    ("bright_yellow", 11),
    ("cadet_blue", 73),
    ("chartreuse1", 118),
    ("chartreuse2", 112),
    ("chartreuse3", 76),
    ("chartreuse4", 64),
    ("cornflower_blue", 69),
    ("cornsilk1", 230),
    ("cyan", 6),
    ("cyan1", 51),
    ("cyan2", 50),
    ("cyan3", 43),
    ("dark_blue", 18),
    ("dark_cyan", 36),
    ("dark_goldenrod", 136),
    ("dark_green", 22),
    ("dark_khaki", 143),
    ("dark_magenta", 91),
    ("dark_olive_green1", 192),
    ("dark_olive_green2", 155),
    ("dark_olive_green3", 149),
    ("dark_orange", 208),
    ("dark_orange3", 166),
    ("dark_red", 88),
    ("dark_sea_green", 108),
    ("dark_sea_green1", 193),
    ("dark_sea_green2", 157),
    ("dark_sea_green3", 150),
    ("dark_sea_green4", 71),
    ("dark_slate_gray1", 123),
    ("dark_slate_gray2", 87),
    ("dark_slate_gray3", 116),
    ("dark_turquoise", 44),
    ("dark_violet", 128),
    ("deep_pink1", 199),
    ("deep_pink2", 197),
    ("deep_pink3", 162),
    ("deep_pink4", 125),
    ("deep_sky_blue1", 39),
    ("deep_sky_blue2", 38),
    ("deep_sky_blue3", 32),
    ("deep_sky_blue4", 25),
    ("dodger_blue1", 33),
    ("dodger_blue2", 27),
    ("dodger_blue3", 26),
    ("gold1", 220),
    ("gold3", 178),
    ("gray0", 16),
    ("gray100", 231),
    ("gray11", 234),
    ("gray15", 235),
    ("gray19", 236),
    ("gray23", 237),
    ("gray27", 238),
    ("gray3", 232),
    ("gray30", 239),
    ("gray35", 240),
    ("gray37", 59),
    ("gray39", 241),
    ("gray42", 242),
    ("gray46", 243),
    ("gray50", 244),
    ("gray53", 102),
    ("gray54", 245),
    ("gray58", 246),
    ("gray62", 247),
    ("gray63", 139),
    ("gray66", 248),
    ("gray69", 145),
    ("gray7", 233),
    ("gray70", 249),
    ("gray74", 250),
    ("gray78", 251),
    ("gray82", 252),
    ("gray84", 188),
    ("gray85", 253),
    ("gray89", 254),
    ("gray93", 255),
    ("green", 2),
    ("green1", 46),
    ("green3", 40),
    ("green4", 28),
    ("green_yellow", 154),
    ("grey0", 16),
    ("grey100", 231),
    ("grey11", 234),
    ("grey15", 235),
    ("grey19", 236),
    ("grey23", 237),
    ("grey27", 238),
    ("grey3", 232),
    ("grey30", 239),
    ("grey35", 240),
    ("grey37", 59),
    ("grey39", 241),
    ("grey42", 242),
    ("grey46", 243),
    ("grey50", 244),
    ("grey53", 102),
    ("grey54", 245),
    ("grey58", 246),
    ("grey62", 247),
    ("grey63", 139),
    ("grey66", 248),
    ("grey69", 145),
    ("grey7", 233),
    ("grey70", 249),
    ("grey74", 250),
    ("grey78", 251),
    ("grey82", 252),
    ("grey84", 188),
    ("grey85", 253),
    ("grey89", 254),
    ("grey93", 255),
    ("honeydew2", 194),
    ("hot_pink", 206),
    ("hot_pink2", 169),
    ("hot_pink3", 168),
    ("indian_red", 167),
    ("indian_red1", 204),
    ("khaki1", 228),
    ("khaki3", 185),
    ("light_coral", 210),
    ("light_cyan1", 195),
    ("light_cyan3", 152),
    ("light_goldenrod1", 227),
    ("light_goldenrod2", 222),
    ("light_goldenrod3", 179),
    ("light_green", 120),
    ("light_pink1", 217),
    ("light_pink3", 174),
    ("light_pink4", 95),
    ("light_salmon1", 216),
    ("light_salmon3", 173),
    ("light_sea_green", 37),
    ("light_sky_blue1", 153),
    ("light_sky_blue3", 110),
    ("light_slate_blue", 105),
    ("light_slate_gray", 103),
    ("light_slate_grey", 103),
    ("light_steel_blue", 147),
    ("light_steel_blue1", 189),
    ("light_steel_blue3", 146),
    ("light_yellow3", 187),
    ("magenta", 5),
    ("magenta1", 201),
    ("magenta2", 200),
    ("magenta3", 164),
    ("medium_orchid", 134),
    ("medium_orchid1", 207),
    ("medium_orchid3", 133),
    ("medium_purple", 104),
    ("medium_purple1", 141),
    ("medium_purple2", 140),
    ("medium_purple3", 98),
    ("medium_purple4", 60),
    ("medium_spring_green", 49),
    ("medium_turquoise", 80),
    ("medium_violet_red", 126),
    ("misty_rose1", 224),
    ("misty_rose3", 181),
    ("navajo_white1", 223),
    ("navajo_white3", 144),
    ("navy_blue", 17),
    ("orange1", 214),
    ("orange3", 172),
    ("orange4", 94),
    ("orange_red1", 202),
    ("orchid", 170),
    ("orchid1", 213),
    ("orchid2", 212),
    ("pale_green1", 156),
    ("pale_green3", 114),
    ("pale_turquoise1", 159),
    ("pale_turquoise4", 66),
    ("pale_violet_red1", 211),
    ("pink1", 218),
    ("pink3", 175),
    ("plum1", 219),
    ("plum2", 183),
    ("plum3", 176),
    ("plum4", 96),
    ("purple", 129),
    ("purple3", 56),
    ("purple4", 55),
    ("red", 1),
    ("red1", 196),
    ("red3", 160),
    ("rosy_brown", 138),
    ("royal_blue1", 63),
    ("salmon1", 209),
    ("sandy_brown", 215),
    ("sea_green1", 85),
    ("sea_green2", 83),
    ("sea_green3", 78),
    ("sky_blue1", 117),
    ("sky_blue2", 111),
    ("sky_blue3", 74),
    ("slate_blue1", 99),
    ("slate_blue3", 62),
    ("spring_green1", 48),
    ("spring_green2", 47),
    ("spring_green3", 41),
    ("spring_green4", 29),
    ("steel_blue", 67),
    ("steel_blue1", 81),
    ("steel_blue3", 68),
    ("tan", 180),
    ("thistle1", 225),
    ("thistle3", 182),
    ("turquoise2", 45),
    ("turquoise4", 30),
    ("violet", 177),
    ("wheat1", 229),
    ("wheat4", 101),
    ("white", 7),
    ("yellow", 3),
    ("yellow1", 226),
    ("yellow2", 190),
    ("yellow3", 184),
    ("yellow4", 106),
];
const BOXES: &[&str] = &[
    "ASCII",
    "ASCII2",
    "ASCII_DOUBLE_HEAD",
    "SQUARE",
    "SQUARE_DOUBLE_HEAD",
    "MINIMAL",
    "MINIMAL_HEAVY_HEAD",
    "MINIMAL_DOUBLE_HEAD",
    "SIMPLE",
    "SIMPLE_HEAD",
    "SIMPLE_HEAVY",
    "HORIZONTALS",
    "ROUNDED",
    "HEAVY",
    "HEAVY_EDGE",
    "HEAVY_HEAD",
    "DOUBLE",
    "DOUBLE_EDGE",
    "MARKDOWN",
];
const SPINNERS: &[&str] = &[
    "aesthetic",
    "arc",
    "arrow",
    "arrow2",
    "arrow3",
    "balloon",
    "balloon2",
    "betaWave",
    "bounce",
    "bouncingBall",
    "bouncingBar",
    "boxBounce",
    "boxBounce2",
    "christmas",
    "circle",
    "circleHalves",
    "circleQuarters",
    "clock",
    "dots",
    "dots10",
    "dots11",
    "dots12",
    "dots2",
    "dots3",
    "dots4",
    "dots5",
    "dots6",
    "dots7",
    "dots8",
    "dots8Bit",
    "dots9",
    "dqpb",
    "earth",
    "flip",
    "grenade",
    "growHorizontal",
    "growVertical",
    "hamburger",
    "hearts",
    "layer",
    "line",
    "line2",
    "material",
    "monkey",
    "moon",
    "noise",
    "pipe",
    "point",
    "pong",
    "runner",
    "shark",
    "simpleDots",
    "simpleDotsScrolling",
    "smiley",
    "squareCorners",
    "squish",
    "star",
    "star2",
    "toggle",
    "toggle10",
    "toggle11",
    "toggle12",
    "toggle13",
    "toggle2",
    "toggle3",
    "toggle4",
    "toggle5",
    "toggle6",
    "toggle7",
    "toggle8",
    "toggle9",
    "triangle",
    "weather",
];
pub fn ansi_rgb(n: u8) -> [u8; 3] {
    const STANDARD: [[u8; 3]; 16] = [
        [0, 0, 0],
        [128, 0, 0],
        [0, 128, 0],
        [128, 128, 0],
        [0, 0, 128],
        [128, 0, 128],
        [0, 128, 128],
        [192, 192, 192],
        [128, 128, 128],
        [255, 0, 0],
        [0, 255, 0],
        [255, 255, 0],
        [0, 0, 255],
        [255, 0, 255],
        [0, 255, 255],
        [255, 255, 255],
    ];
    match n {
        0..=15 => STANDARD[n as usize],
        16..=231 => {
            let i = n - 16;
            let channel = |v: u8| if v == 0 { 0 } else { 55 + v * 40 };
            [channel(i / 36), channel(i / 6 % 6), channel(i % 6)]
        }
        _ => [8 + (n - 232) * 10; 3],
    }
}
fn is_hex(s: &str) -> bool {
    s.len() == 7 && s.starts_with('#') && s.as_bytes()[1..].iter().all(u8::is_ascii_hexdigit)
}
pub fn rgb(s: &str) -> Option<[u8; 3]> {
    let s = s.trim().to_ascii_lowercase();
    if s == "default" {
        return Some([0; 3]);
    }
    if is_hex(&s) {
        return Some([
            u8::from_str_radix(&s[1..3], 16).ok()?,
            u8::from_str_radix(&s[3..5], 16).ok()?,
            u8::from_str_radix(&s[5..7], 16).ok()?,
        ]);
    }
    if let Some(n) = s.strip_prefix("color(").and_then(|v| v.strip_suffix(')')) {
        return Some(ansi_rgb(n.parse().ok()?));
    }
    if let Some(parts) = s.strip_prefix("rgb(").and_then(|v| v.strip_suffix(')')) {
        let values: Vec<_> = parts
            .split(',')
            .map(|s| s.trim().parse::<u8>())
            .collect::<Result<_, _>>()
            .ok()?;
        return values.try_into().ok();
    }
    ANSI_NAMES
        .binary_search_by_key(&s.as_str(), |(k, _)| *k)
        .ok()
        .map(|idx| ansi_rgb(ANSI_NAMES[idx].1))
}

pub fn relative_luminance(color: &str) -> Result<f64, String> {
    let channels = rgb(color).ok_or_else(|| format!("Invalid color: {color}"))?;
    let linear = channels.map(|v| {
        let c = v as f64 / 255.;
        if c <= 0.04045 {
            c / 12.92
        } else {
            ((c + 0.055) / 1.055).powf(2.4)
        }
    });
    Ok(0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2])
}

fn valid_style(section: &str, s: &str) -> bool {
    let mut words = s.split_whitespace();
    let attr = |w: &str| {
        matches!(
            w,
            "bold"
                | "b"
                | "dim"
                | "d"
                | "italic"
                | "i"
                | "underline"
                | "u"
                | "blink"
                | "blink2"
                | "reverse"
                | "r"
                | "conceal"
                | "c"
                | "strike"
                | "s"
                | "underline2"
                | "frame"
                | "encircle"
                | "overline"
                | "o"
        )
    };
    while let Some(w) = words.next() {
        let w = w.to_ascii_lowercase();
        let w = w.as_str();
        if section == "terminal_styles" || section == "syntax.tokens" {
            if matches!(
                w,
                "noinherit"
                    | "noinheritance"
                    | "nobold"
                    | "noitalic"
                    | "nounderline"
                    | "noblink"
                    | "noreverse"
                    | "nodim"
                    | "transparent"
                    | "hidden"
                    | "nohidden"
                    | "ansidefault"
                    | "roman"
                    | "sans"
                    | "mono"
            ) {
                continue;
            }
            if let Some(color) = w
                .strip_prefix("bg:")
                .or_else(|| w.strip_prefix("fg:"))
                .or_else(|| w.strip_prefix("border:"))
            {
                if rgb(color).is_some() || color.starts_with("ansi") && rgb(&color[4..]).is_some() {
                    continue;
                }
                return false;
            }
        }
        match w {
            "none" => continue,
            "link" => {
                if words.next().is_none() {
                    return false;
                }
            }
            "not" => {
                if !words.next().is_some_and(attr) {
                    return false;
                }
            }
            "on" => {
                if words.next().and_then(rgb).is_none() {
                    return false;
                }
            }
            _ if attr(w) || rgb(w).is_some() => continue,
            _ => return false,
        }
    }
    true
}

fn same_type(a: &Value, b: &Value) -> bool {
    match (a, b) {
        (Value::Number(x), Value::Number(y)) => x.is_f64() == y.is_f64(),
        _ => std::mem::discriminant(a) == std::mem::discriminant(b),
    }
}
fn unbox(v: &TomlValue) -> Value {
    match v {
        TomlValue::String(s) => json!(s.value()),
        TomlValue::Boolean(b) => json!(b.value()),
        TomlValue::Float(n) => json!(n.value()),
        TomlValue::Integer(n) => json!(n.value()),
        TomlValue::Datetime(d) => json!(d.value().to_string()),
        TomlValue::Array(a) => Value::Array(a.iter().map(unbox).collect()),
        TomlValue::InlineTable(t) => {
            Value::Object(t.iter().map(|(k, v)| (k.to_owned(), unbox(v))).collect())
        }
    }
}
fn unpack(table: &Table) -> JsonMap {
    let mut out = JsonMap::new();
    for (key, item) in table.iter() {
        let val = match item {
            Item::None => continue,
            Item::Value(v) => unbox(v),
            Item::Table(t) => Value::Object(unpack(t)),
            Item::ArrayOfTables(a) => {
                Value::Array(a.iter().map(|t| Value::Object(unpack(t))).collect())
            }
        };
        out.insert(key.into(), val);
    }
    out
}
fn item_from_value(v: &Value) -> Result<Item, String> {
    Ok(match v {
        Value::Bool(b) => toml_edit::value(*b),
        Value::String(s) => toml_edit::value(s.as_str()),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                toml_edit::value(i)
            } else {
                toml_edit::value(n.as_f64().ok_or("Invalid number")?)
            }
        }
        Value::Null => return Err("TOML does not support null".into()),
        Value::Array(values) => {
            let mut a = toml_edit::Array::new();
            for value in values {
                a.push(
                    item_from_value(value)?
                        .into_value()
                        .map_err(|_| "Invalid array entry")?,
                );
            }
            toml_edit::value(a)
        }
        Value::Object(data) => {
            let mut child = Table::new();
            for (key, value) in data {
                child.insert(key, item_from_value(value)?);
            }
            Item::Table(child)
        }
    })
}
fn update_doc(table: &mut dyn toml_edit::TableLike, key: &str, v: &Value) -> Result<(), String> {
    if let Some((head, tail)) = key.split_once('.') {
        if !table.contains_key(head) {
            table.insert(head, Item::Table(Table::new()));
        }
        let current = table
            .get_mut(head)
            .and_then(Item::as_table_like_mut)
            .ok_or_else(|| format!("Expected TOML table: {head}"))?;
        return update_doc(current, tail, v);
    }
    let mut item = item_from_value(v)?;
    if let Some(previous) = table.get_mut(key) {
        if let (Some(old), Some(new)) = (previous.as_value(), item.as_value_mut()) {
            *new.decor_mut() = old.decor().clone();
        }
        *previous = item;
    } else {
        table.insert(key, item);
    }
    Ok(())
}

struct Appearance {
    resolved: JsonMap,
    extend: Option<Value>,
    variant: Option<Value>,
}

#[derive(Default)]
struct State {
    documents: IndexMap<PathBuf, (FileStamp, JsonMap)>,
    active: Option<Appearance>,
    revision: u64,
    load_error: Option<String>,
    resolved_stamps: IndexMap<PathBuf, Result<FileStamp, String>>,
    failed_read: Option<(PathBuf, Result<FileStamp, String>)>,
    defaults: Option<JsonMap>,
    defaults_stamp: Option<FileStamp>,
    bundle_root: Option<PathBuf>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AppearanceIo {
    Stat,
    Read,
    ResolveBundle,
}
pub type AppearanceObserver = Arc<dyn Fn(AppearanceIo, &Path) + Send + Sync>;

pub struct UiSettingsAdapter {
    observer: Option<AppearanceObserver>,
    general: Arc<dyn SettingsPort>,
    pub file: PathBuf,
    lock_path: PathBuf,
    state: Mutex<State>,
}

impl UiSettingsAdapter {
    pub fn new(general: Arc<dyn SettingsPort>, file: impl Into<PathBuf>) -> Self {
        let file = file.into();
        let mut name = file.file_name().unwrap_or_default().to_owned();
        name.push(".lock");
        let lock_path = file.with_file_name(name);
        Self {
            general,
            file,
            lock_path,
            observer: None,
            state: Mutex::new(State::default()),
        }
    }
    /// Per-adapter observer; cached renderer lookups never invoke this.
    pub fn with_observer(mut self, observer: AppearanceObserver) -> Self {
        self.observer = Some(observer);
        self
    }
    fn stamp(&self, file: &Path) -> Result<FileStamp, String> {
        if let Some(observer) = &self.observer {
            observer(AppearanceIo::Stat, file);
        }
        FileStamp::read(file).map_err(err)
    }
    /// Alternate bundle root for relocatable installs and isolated tests.
    pub fn with_bundle_root(self, bundle: impl Into<PathBuf>) -> Self {
        self.state.lock().bundle_root = Some(bundle.into());
        self
    }
    fn _builtin_directory(&self, state: &mut State) -> PathBuf {
        state
            .bundle_root
            .get_or_insert_with(|| {
                let path = resource_path(&["_bundle", "ui"]);
                if let Some(observer) = &self.observer {
                    observer(AppearanceIo::ResolveBundle, &path);
                }
                path
            })
            .clone()
    }
    fn parse(&self, file: &Path) -> Result<DocumentMut, String> {
        if let Some(observer) = &self.observer {
            observer(AppearanceIo::Read, file);
        }
        fs::read_to_string(file)
            .map_err(err)?
            .parse::<DocumentMut>()
            .map_err(|e| format!("Invalid UI TOML in {}: {e}", file.display()))
    }
    fn _read(&self, state: &mut State, file: &Path) -> Result<JsonMap, String> {
        let current = self.stamp(file).inspect_err(|error| {
            state.failed_read = Some((file.to_owned(), Err(error.clone())));
        })?;
        if let Some((cached, data)) = state.documents.get(file) {
            if *cached == current {
                return Ok(data.clone());
            }
        }
        let document = self.parse(file).inspect_err(|_| {
            state.failed_read = Some((file.to_owned(), Ok(current)));
        })?;
        let data = unpack(document.as_table());
        state
            .documents
            .insert(file.to_owned(), (current, data.clone()));
        Ok(data)
    }
    fn _default_template<'a>(&self, state: &'a mut State) -> Result<&'a JsonMap, String> {
        if state.defaults.is_none() {
            let file = self._builtin_directory(state).join("base.toml");
            state.defaults = Some(self._read(state, &file)?);
            state.defaults_stamp = Some(state.documents[&file].0);
        }
        Ok(state.defaults.as_ref().unwrap())
    }
    fn _parent(&self, state: &mut State, reference: &str, owner: &Path) -> Result<PathBuf, String> {
        if let Some(relative) = reference.strip_prefix("builtin:") {
            let root = resolve_non_strict(&self._builtin_directory(state)).map_err(err)?;
            let parent = resolve_non_strict(&root.join(relative)).map_err(err)?;
            if !parent.starts_with(root) {
                return Err(format!(
                    "Bundled UI path escapes its resource directory: {reference}"
                ));
            }
            return Ok(parent);
        }
        let path = expanduser(Path::new(reference)).map_err(err)?;
        resolve_non_strict(&owner.parent().unwrap_or(Path::new(".")).join(path)).map_err(err)
    }
    fn _resolve(
        &self,
        state: &mut State,
        file: &Path,
        chain: &[PathBuf],
        local: Option<&JsonMap>,
        variant: &str,
    ) -> Result<JsonMap, String> {
        let file = resolve_non_strict(file).map_err(err)?;
        if chain.contains(&file) {
            let cycle = chain
                .iter()
                .chain(std::iter::once(&file))
                .map(|p| p.display().to_string())
                .collect::<Vec<_>>()
                .join(" -> ");
            return Err(format!("UI inheritance cycle: {cycle}"));
        }
        let parsed;
        let local = if let Some(data) = local {
            data
        } else {
            parsed = self._read(state, &file)?;
            &parsed
        };
        let mut base = JsonMap::new();
        if let Some(reference) = local.get("extend") {
            let reference = reference
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .ok_or_else(|| {
                    format!("{}: extend must be one nonempty file path", file.display())
                })?;
            let parent = self._parent(state, reference, &file)?;
            let mut ancestors = chain.to_vec();
            ancestors.push(file);
            base = self._resolve(state, &parent, &ancestors, None, variant)?;
        }
        let mut merged = _merge(&base, local);
        if matches!(variant, "dark" | "light") {
            if let Some(section) = local.get(variant).and_then(Value::as_object) {
                merged = _merge(&merged, section);
            }
        }
        merged.shift_remove("dark");
        merged.shift_remove("light");
        Ok(merged)
    }

    fn _validate(
        &self,
        data: &JsonMap,
        template: &JsonMap,
        colors: &JsonMap,
        path: &str,
    ) -> Result<(), String> {
        let file = self.file.display();
        let text = json!("");
        for (key, value) in data {
            let location = format!("{path}{key}");
            if path.is_empty() && key == "variant" {
                if !matches!(value.as_str(), Some("dark" | "light")) {
                    return Err(format!("{file}: variant must be dark or light"));
                }
                continue;
            }
            let expected = if let Some(t) = template.get(key) {
                t
            } else {
                match path {
                    "tools." => &template["_default"],
                    "syntax.tokens." | "colors." => &text,
                    "tool_categories." => &template["files"],
                    _ if path.starts_with("tools.") && key == "color" => &text,
                    _ => return Err(format!("{file}: unknown UI setting {location}")),
                }
            };
            if !same_type(value, expected) {
                return Err(format!("{file}: invalid type for {location}"));
            }
            let s = value.as_str().unwrap_or_default();
            if let Value::Object(obj) = value {
                self._validate(
                    obj,
                    expected.as_object().unwrap(),
                    colors,
                    &format!("{location}."),
                )?;
            } else if path == "colors."
                || (path == "diff_colors." && !key.starts_with("prefix") && truthy(value))
            {
                if rgb(s).is_none() {
                    return Err(format!("{file}: invalid color at {location}: {s}"));
                }
            } else if (path == "symbols."
                && matches!(
                    key.as_str(),
                    "horizontal"
                        | "input_cursor"
                        | "password"
                        | "input_edge"
                        | "progress_filled"
                        | "progress_empty"
                        | "phase_active"
                        | "bullet"
                        | "multiplier"
                ))
                || (path == "menu_icons."
                    && matches!(key.as_str(), "bar_filled" | "bar_empty" | "swatch"))
            {
                if s.width() != 1 {
                    return Err(format!("{file}: {location} must occupy one terminal cell"));
                }
            } else if path == "borders." {
                if !BOXES.contains(&s) {
                    return Err(format!("{file}: invalid border at {location}: {s}"));
                }
            } else if location == "animation.max_fps" && !matches!(value.as_u64(), Some(1..=240)) {
                return Err(format!("{file}: {location} must be between 1 and 240"));
            } else if path == "animation."
                && matches!(key.as_str(), "shimmer_radius" | "shimmer_step_seconds")
                && value.as_f64().is_some_and(|v| v <= 0.)
            {
                return Err(format!("{file}: {location} must be positive"));
            } else if key == "color_role" && !colors.contains_key(s) {
                return Err(format!("{file}: unknown color role at {location}: {s}"));
            } else if value.as_f64().is_some_and(|v| v < 0.) {
                return Err(format!("{file}: {location} cannot be negative"));
            } else if let Some(a) = value.as_array() {
                if expected
                    .as_array()
                    .unwrap()
                    .first()
                    .is_some_and(|t| a.iter().any(|v| !same_type(v, t)))
                {
                    return Err(format!("{file}: invalid array entries at {location}"));
                }
                if path == "paddings." {
                    if !matches!(a.len(), 1 | 2 | 4) {
                        return Err(format!(
                            "{file}: {location} requires one, two or four entries"
                        ));
                    }
                    if a.iter().any(|v| v.as_f64().is_some_and(|v| v < 0.)) {
                        return Err(format!(
                            "{file}: {location} cannot contain negative padding"
                        ));
                    }
                }
            }
        }
        if path == "animation." && !data.get("preview_brightness").is_some_and(truthy) {
            return Err(format!(
                "{file}: animation.preview_brightness cannot be empty"
            ));
        }
        if path == "spinner." {
            if !data.get("frames").is_some_and(truthy) {
                return Err(format!("{file}: spinner.frames cannot be empty"));
            }
            let name = data
                .get("rich_name")
                .and_then(Value::as_str)
                .unwrap_or_default();
            if !SPINNERS.contains(&name) {
                return Err(format!("{file}: unknown Rich spinner: {name}"));
            }
        }
        if path == "diff."
            && !matches!(
                data.get("mode").and_then(Value::as_str),
                Some("inline" | "side_by_side")
            )
        {
            return Err(format!("{file}: diff.mode must be inline or side_by_side"));
        }
        Ok(())
    }

    fn _checked(
        &self,
        state: &mut State,
        local: &JsonMap,
        require_hex_colors: bool,
    ) -> Result<JsonMap, String> {
        let base = self._default_template(state)?.clone();
        let variant = local
            .get("variant")
            .and_then(Value::as_str)
            .unwrap_or("dark");
        let mut resolved = self._resolve(state, &self.file, &[], Some(local), variant)?;
        let empty = JsonMap::new();
        let colors = resolved
            .get("colors")
            .and_then(Value::as_object)
            .unwrap_or(&empty);
        self._validate(&resolved, &base, colors, "")?;
        for key in base.keys() {
            if !resolved.contains_key(key) {
                return Err(format!(
                    "{}: missing UI section {key}, extend a complete base",
                    self.file.display()
                ));
            }
        }
        if require_hex_colors {
            let invalid = colors
                .iter()
                .filter(|(_, v)| !v.as_str().is_some_and(is_hex))
                .map(|(k, _)| format!("colors.{k}"))
                .collect::<Vec<_>>();
            if !invalid.is_empty() {
                return Err(format!(
                    "{}: use \"#RRGGBB\" for ANSI renderers",
                    invalid.join(", ")
                ));
            }
        }
        _resolve_color_roles(&mut resolved)?;
        for section in [
            "styles",
            "markdown_styles",
            "terminal_styles",
            "syntax.tokens",
        ] {
            let styles = if section == "syntax.tokens" {
                &resolved["syntax"]["tokens"]
            } else {
                &resolved[section]
            };
            for (key, value) in styles.as_object().ok_or("Expected style table")? {
                let s = value.as_str().ok_or("Expected style string")?;
                if !valid_style(section, s) {
                    return Err(format!(
                        "{}: invalid style at {section}.{key}: {s}",
                        self.file.display()
                    ));
                }
            }
        }
        for name in ["background", "highlight"] {
            if resolved["syntax"][name].as_str().and_then(rgb).is_none() {
                return Err(format!(
                    "{}: invalid color at syntax.{name}",
                    self.file.display()
                ));
            }
        }
        Ok(resolved)
    }

    pub fn resolve_theme(&self, variant: &str) -> Result<JsonMap, String> {
        let mut state = self.state.lock();
        let file = resolve_non_strict(&self.file).map_err(err)?;
        let mut local = self._read(&mut state, &file)?;
        for name in ["dark", "light"] {
            if local.get(name).is_some_and(|v| !v.is_object()) {
                return Err(format!(
                    "{}: {name} must be a TOML table",
                    self.file.display()
                ));
            }
        }
        local.insert("variant".into(), json!(variant));
        self._checked(&mut state, &local, true)
    }

    fn _ensure_local(&self, state: &mut State) -> Result<(), String> {
        if !self.file.exists() {
            let _guard = lock_file(&self.lock_path).map_err(err)?;
            self._local(state)?;
        }
        Ok(())
    }

    fn _local(&self, state: &mut State) -> Result<DocumentMut, String> {
        if self.file.exists() {
            return self.parse(&self.file);
        }
        let legacy = self.file.with_extension("json");
        let mut data = JsonMap::new();
        if legacy.exists() {
            let value: Value =
                serde_json::from_slice(&fs::read(&legacy).map_err(err)?).map_err(err)?;
            let Value::Object(object) = value else {
                return Err(format!(
                    "UI settings file must contain a JSON object: {}",
                    legacy.display()
                ));
            };
            data = object;
        }
        let mut document = DocumentMut::new();
        document["extend"] = toml_edit::value("builtin:themes/necli.toml");
        let colors = self.general.get("theme_custom", json!({}));
        if truthy(&colors) {
            document["colors"] = item_from_value(&colors)?;
        }
        let mut runtime = JsonMap::new();
        for (section, mut values) in data {
            if let Some(map) = values.as_object_mut() {
                map.retain(|_, v| !v.is_null());
                for key in ["first_run_shown", "max_concurrency"] {
                    if let Some(value) = map.shift_remove(key) {
                        runtime.insert(format!("{section}.{key}"), value);
                    }
                }
            }
            document[&section] = item_from_value(&values)?;
        }
        self._checked(state, &unpack(document.as_table()), false)?;
        for (key, value) in runtime {
            self.general.set_value(&key, value)?;
        }
        atomic_write_text(&self.file, &document.to_string()).map_err(err)?;
        Ok(document)
    }

    pub fn refresh_appearance(&self) -> Result<(), String> {
        let mut state = self.state.lock();
        for (file, stored) in &state.resolved_stamps {
            let current = self.stamp(file);
            if current != *stored {
                state.resolved_stamps.clear();
                state.defaults = None;
                state.defaults_stamp = None;
                current?;
                break;
            }
        }
        Ok(())
    }
    fn load_appearance(&self, state: &mut State, mut local: JsonMap) -> Result<Appearance, String> {
        let resolved = self._checked(state, &local, false)?;
        Ok(Appearance {
            resolved,
            extend: local.shift_remove("extend"),
            variant: local.shift_remove("variant"),
        })
    }

    fn _appearance(&self, state: &mut State) -> Result<(), String> {
        if !state.resolved_stamps.is_empty() {
            return Ok(());
        }

        state.documents.clear();
        state.failed_read = None;
        let loaded = self
            ._ensure_local(state)
            .and_then(|_| self._read(state, &self.file))
            .and_then(|local| self.load_appearance(state, local));
        for (file, (stamp, _)) in &state.documents {
            state.resolved_stamps.insert(file.clone(), Ok(*stamp));
        }
        if let Some((file, stamp)) = state.failed_read.take() {
            state.resolved_stamps.insert(file, stamp);
        }
        if let Some(stamp) = state.defaults_stamp {
            let base = self._builtin_directory(state).join("base.toml");
            state.resolved_stamps.insert(base, Ok(stamp));
        }
        if !state.resolved_stamps.contains_key(&self.file) {
            for path in [self.file.clone(), self.file.with_extension("json")] {
                let stamp = self.stamp(&path);
                state.resolved_stamps.insert(path, stamp);
            }
        }

        let appearance = match loaded {
            Ok(appearance) => {
                state.load_error = None;
                appearance
            }
            Err(error) => {
                log::error!("{error}");
                state.load_error = Some(error);
                if state.active.is_some() {
                    return Ok(());
                }
                let mut local = JsonMap::new();
                local.insert("extend".into(), json!("builtin:themes/necli.toml"));
                match self.load_appearance(state, local) {
                    Ok(appearance) => appearance,
                    Err(error) => {
                        if let Some((file, stamp)) = state.failed_read.take() {
                            state.resolved_stamps.insert(file, stamp);
                        }
                        log::error!("{error}");
                        return Ok(());
                    }
                }
            }
        };
        state.active = Some(appearance);
        state.revision += 1;
        Ok(())
    }
    pub fn appearance_revision(&self) -> Result<u64, String> {
        let mut state = self.state.lock();
        self._appearance(&mut state)?;
        Ok(state.revision)
    }

    fn themes(&self, state: &mut State) -> Result<Value, String> {
        let builtin = self._builtin_directory(state).join("themes");
        let local = self
            .file
            .parent()
            .unwrap_or_else(|| Path::new("."))
            .join("themes");
        let mut result = JsonMap::new();
        for (dir, prefix) in [(&builtin, ""), (&local, "themes/")] {
            if !dir.is_dir() {
                continue;
            }
            let mut files = fs::read_dir(dir)
                .map_err(err)?
                .map(|e| e.map(|e| e.path()))
                .collect::<Result<Vec<_>, _>>()
                .map_err(err)?;
            files.sort();
            for path in files {
                if path.extension().is_none_or(|s| s != "toml") {
                    continue;
                }
                let name = format!(
                    "{prefix}{}",
                    path.file_stem().unwrap_or_default().to_string_lossy()
                );
                let mut dark = self._resolve(state, &path, &[], None, "dark")?;
                let mut light = self._resolve(state, &path, &[], None, "light")?;
                _resolve_color_roles(&mut dark)?;
                _resolve_color_roles(&mut light)?;
                let theme = if dark != light {
                    json!({"variants":["dark","light"],"dark":dark,"light":light})
                } else {
                    let color = dark["colors"]["bg_output"]
                        .as_str()
                        .ok_or("Missing colors.bg_output")?;
                    let polarity = if relative_luminance(color)? >= 0.5 {
                        "light"
                    } else {
                        "dark"
                    };
                    json!({"variants":[polarity],(polarity):dark})
                };
                result.insert(name, theme);
            }
        }
        Ok(Value::Object(result))
    }

    pub fn try_get(&self, key: &str, default: Value) -> Result<Value, String> {
        self.lookup(key, default, true)
    }

    fn lookup(&self, key: &str, default: Value, strict: bool) -> Result<Value, String> {
        let mut state = self.state.lock();
        match key {
            "ui.defaults" => return Ok(Value::Object(self._default_template(&mut state)?.clone())),
            "ui.themes" => return self.themes(&mut state),
            "mascot.first_run_shown" | "subagent.max_concurrency" => {
                self._ensure_local(&mut state)?;
                drop(state);
                return Ok(self.general.get(key, default));
            }
            _ => {}
        }
        let root = key.split('.').next().unwrap_or("");
        if !self._default_template(&mut state)?.contains_key(root)
            && !matches!(key, "extend" | "variant" | "ui.resolved")
        {
            drop(state);
            return Ok(self.general.get(key, default));
        }
        self._appearance(&mut state)?;
        if let Some(error) = &state.load_error {
            if strict {
                return Err(error.clone());
            }
        }
        let Some(active) = &state.active else {
            return Ok(default);
        };
        match key {
            "extend" => Ok(active.extend.clone().unwrap_or(default)),
            "variant" => Ok(active.variant.clone().unwrap_or(default)),
            "ui.resolved" => Ok(Value::Object(active.resolved.clone())),
            _ => Ok(_value(&active.resolved, key).cloned().unwrap_or(default)),
        }
    }

    pub fn get(&self, key: &str, default: Value) -> Value {
        // The narrow SettingsPort API cannot carry a configuration error.
        // Fallible UI entry points use try_get/appearance_revision directly.
        self.lookup(key, default.clone(), false)
            .unwrap_or_else(|error| {
                log::error!("{error}");
                default
            })
    }

    fn owns(roots: &JsonMap, key: &str) -> bool {
        !matches!(key, "mascot.first_run_shown" | "subagent.max_concurrency")
            && (matches!(key, "extend" | "variant")
                || roots.contains_key(key.split('.').next().unwrap_or("")))
    }
    pub fn set_value(&self, key: &str, value: Value) -> Result<(), String> {
        if !Self::owns(self._default_template(&mut self.state.lock())?, key) {
            return self.general.set_value(key, value);
        }
        self.set_values(JsonMap::from_iter([(key.into(), value)]))
    }
    pub fn set_values(&self, values: JsonMap) -> Result<(), String> {
        let mut state = self.state.lock();
        let roots = self._default_template(&mut state)?;
        let count = values.keys().filter(|k| Self::owns(roots, k)).count();
        if count == 0 {
            drop(state);
            return self.general.set_values(values);
        }
        if count != values.len() {
            return Err("An update cannot mix appearance and general settings".into());
        }
        {
            let _guard = lock_file(&self.lock_path).map_err(err)?;
            let mut document = self._local(&mut state)?;
            for (key, value) in values {
                update_doc(document.as_table_mut(), &key, &value)?;
            }
            self._checked(&mut state, &unpack(document.as_table()), false)?;
            atomic_write_text(&self.file, &document.to_string()).map_err(err)?;
        }
        state.resolved_stamps.clear();
        Ok(())
    }
}
impl SettingsPort for UiSettingsAdapter {
    fn get(&self, key: &str, default: Value) -> Value {
        // Frame-local renderers access this adapter through the settings port.
        // The revision belongs to this adapter; it is not a persisted setting.
        if key == "appearance_revision" {
            return self
                .appearance_revision()
                .map(Value::from)
                .unwrap_or(default);
        }
        Self::get(self, key, default)
    }
    fn set_value(&self, key: &str, value: Value) -> Result<(), String> {
        Self::set_value(self, key, value)
    }
    fn set_values(&self, values: JsonMap) -> Result<(), String> {
        Self::set_values(self, values)
    }
}

#[cfg(test)]
mod tests {
    use super::super::settings::SettingsAdapter;
    use super::*;
    #[test]
    fn luminance_and_basic_colors() {
        assert_eq!(relative_luminance("#ffffff").unwrap(), 1.);
        assert_eq!(relative_luminance("black").unwrap(), 0.);
        assert_eq!(rgb("color(89)"), Some([135, 0, 95]));
        assert_eq!(rgb("rgb(255,1,2)"), Some([255, 1, 2]));
        assert!(rgb("not-a-color").is_none());
    }
    #[test]
    fn all_packaged_themes_resolve_in_both_variants() -> Result<(), String> {
        let general: Arc<dyn SettingsPort> = Arc::new(SettingsAdapter::default());
        let d = tempfile::tempdir().map_err(err)?;
        let owner = UiSettingsAdapter::new(general.clone(), d.path().join("ui.toml"));
        let themes = owner.try_get("ui.themes", Value::Null)?;
        for name in ["necli", "copper-tide", "moss-paper", "observatory"] {
            let path = resource_path(&["_bundle", "ui", "themes", &format!("{name}.toml")]);
            let reader = UiSettingsAdapter::new(general.clone(), path);
            for variant in ["dark", "light"] {
                let full = reader.resolve_theme(variant)?;
                assert_eq!(themes[name][variant]["colors"], full["colors"]);
                assert_eq!(full["variant"], variant);
            }
        }
        Ok(())
    }
    #[test]
    fn bundled_escape_and_mixed_writes_rejected() {
        let d = tempfile::tempdir().unwrap();
        let ui = UiSettingsAdapter::new(
            Arc::new(SettingsAdapter::default()),
            d.path().join("ui.toml"),
        );
        assert!(ui
            .set_value("extend", json!("builtin:../foo"))
            .unwrap_err()
            .contains("escapes"));
        assert!(ui
            .set_values(
                json!({"colors.accent":"#000011","language":"fr"})
                    .as_object()
                    .unwrap()
                    .clone()
            )
            .is_err());
    }
}
