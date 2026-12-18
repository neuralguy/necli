use super::super::terminal::ColorDepth;
use super::legacy_read::current_ui_settings;
use crate::{
    core::ports::settings::SettingsPort,
    infrastructure::configuration::ui::{ansi_rgb, rgb},
};
use ratatui::style::Color;
use serde_json::{Map, Value};

/// Detect startup panel color depth independently of the shell and theme previews
pub(crate) fn rich_color_depth() -> ColorDepth {
    let term = std::env::var("TERM")
        .unwrap_or_default()
        .trim()
        .to_ascii_lowercase();
    let color = std::env::var("COLORTERM")
        .unwrap_or_default()
        .trim()
        .to_ascii_lowercase();
    if matches!(term.as_str(), "dumb" | "unknown") {
        ColorDepth::Mono
    } else if matches!(color.as_str(), "truecolor" | "24bit")
        || super::super::terminal::windows_vt()
    {
        ColorDepth::Truecolor
    } else if matches!(term.rsplit('-').next(), Some("256color" | "kitty")) {
        ColorDepth::Ansi256
    } else {
        ColorDepth::Ansi16
    }
}

fn rich_palette([r, g, b]: [u8; 3], depth: ColorDepth) -> u8 {
    if depth == ColorDepth::Ansi256 {
        let low = f64::from(r.min(g).min(b)) / 255.0;
        let high = f64::from(r.max(g).max(b)) / 255.0;
        let light = (high + low) * 0.5;
        let saturation = if high == low {
            0.0
        } else {
            (high - low)
                / if light <= 0.5 {
                    high + low
                } else {
                    2.0 - high - low
                }
        };
        if saturation < 0.15 {
            return match (light * 25.0).round_ties_even() as u8 {
                0 => 16,
                25 => 231,
                gray => 231 + gray,
            };
        }
        let level = |v: u8| {
            let v = f64::from(v);
            (if v < 95.0 {
                v / 95.0
            } else {
                1.0 + (v - 95.0) / 40.0
            })
            .round_ties_even() as u8
        };
        return 16 + 36 * level(r) + 6 * level(g) + level(b);
    }
    // Rich's standard 16-color palette and red-mean weighted RGB distance.
    const COLORS: [[i32; 3]; 16] = [
        [0, 0, 0],
        [170, 0, 0],
        [0, 170, 0],
        [170, 85, 0],
        [0, 0, 170],
        [170, 0, 170],
        [0, 170, 170],
        [170, 170, 170],
        [85, 85, 85],
        [255, 85, 85],
        [85, 255, 85],
        [255, 255, 85],
        [85, 85, 255],
        [255, 85, 255],
        [85, 255, 255],
        [255, 255, 255],
    ];
    let [r, g, b] = [r, g, b].map(i32::from);
    (0..16)
        .min_by_key(|&i| {
            let [red, green, blue] = COLORS[i];
            let mean = (r + red) / 2;
            (((512 + mean) * (r - red).pow(2)) >> 8)
                + 4 * (g - green).pow(2)
                + (((767 - mean) * (b - blue).pow(2)) >> 8)
        })
        .unwrap_or(0) as u8
}

pub(crate) fn rich_console_style(
    mut style: ratatui::style::Style,
    depth: ColorDepth,
) -> ratatui::style::Style {
    if depth == ColorDepth::Mono {
        return ratatui::style::Style::default();
    }
    let no_color = std::env::var_os("NO_COLOR").is_some_and(|s| !s.is_empty());
    let convert = |color| match color {
        _ if no_color => None,
        Some(Color::Rgb(r, g, b)) if depth != ColorDepth::Truecolor => {
            Some(Color::Indexed(rich_palette([r, g, b], depth)))
        }
        color => color,
    };
    style.fg = convert(style.fg);
    style.bg = convert(style.bg);
    style
}

pub fn rich_style_prefix(definition: &str) -> String {
    let depth = rich_color_depth();
    if depth == ColorDepth::Mono {
        return String::new();
    }
    let no_color = std::env::var_os("NO_COLOR").is_some_and(|s| !s.is_empty());
    if !no_color && depth == ColorDepth::Truecolor {
        return style_prefix(definition).unwrap_or_default();
    }
    let mut tokens = Vec::new();
    for token in definition.split_whitespace() {
        if no_color && (token == "on" || rgb(token).is_some()) {
            continue;
        }
        if let Some(color) =
            rgb(token).filter(|_| token.starts_with('#') || token.starts_with("rgb("))
        {
            let index = rich_palette(color, depth);
            if depth == ColorDepth::Ansi16 {
                tokens.push(ANSI_NAMES[usize::from(index)].to_owned());
            } else {
                tokens.push(format!("color({index})"));
            }
        } else {
            tokens.push(token.to_owned());
        }
    }
    style_prefix(&tokens.join(" ")).unwrap_or_default()
}

fn with_settings<T>(
    settings: Option<&dyn SettingsPort>,
    get: impl FnOnce(&dyn SettingsPort) -> T,
) -> T {
    if let Some(settings) = settings {
        get(settings)
    } else {
        get(current_ui_settings().as_ref())
    }
}

pub fn t(role: &str, settings: Option<&dyn SettingsPort>) -> Result<String, String> {
    with_settings(settings, |s| {
        s.get(&format!("colors.{role}"), Value::Null)
            .as_str()
            .map(str::to_owned)
            .ok_or_else(|| role.to_owned())
    })
}

pub fn ansi_24bit(color: &str) -> Result<String, String> {
    let [r, g, b] = rgb(color).ok_or_else(|| format!("invalid color: {color}"))?;
    Ok(format!("38;2;{r};{g};{b}"))
}

const ANSI_NAMES: [&str; 16] = [
    "black",
    "red",
    "green",
    "yellow",
    "blue",
    "magenta",
    "cyan",
    "white",
    "bright_black",
    "bright_red",
    "bright_green",
    "bright_yellow",
    "bright_blue",
    "bright_magenta",
    "bright_cyan",
    "bright_white",
];

fn sgr_color(color: &str, back: bool) -> Result<Option<String>, String> {
    let color = color.to_ascii_lowercase();
    if color == "default" {
        return Ok(Some(if back { "49" } else { "39" }.into()));
    }
    if let Some(idx) = ANSI_NAMES.iter().position(|&s| s == color) {
        let base = if idx >= 8 { 90 } else { 30 };
        return Ok(Some(
            (base + (idx % 8) + if back { 10 } else { 0 }).to_string(),
        ));
    }
    if let Some(hex) = rgb(&color) {
        let k = if back { 48 } else { 38 };
        let [r, g, b] = hex;
        if let Some(i) = color
            .strip_prefix("color(")
            .and_then(|s| s.strip_suffix(')'))
            .and_then(|s| s.parse::<u8>().ok())
        {
            return Ok(Some(format!("{k};5;{i}")));
        }
        if !(color.starts_with('#') || color.starts_with("rgb(")) {
            if let Some(i) = (16..=u8::MAX).find(|&i| ansi_rgb(i) == hex) {
                return Ok(Some(format!("{k};5;{i}")));
            }
        }
        return Ok(Some(format!("{k};2;{r};{g};{b}")));
    }
    Err(format!("invalid style color: {color}"))
}

/// Translate a Rich-compatible stored style prefix to Crossterm/VT attributes.
pub fn ansi_style(name: &str, settings: Option<&dyn SettingsPort>) -> Result<String, String> {
    let value = with_settings(settings, |s| s.get(&format!("styles.{name}"), Value::Null));
    let def = value
        .as_str()
        .ok_or_else(|| format!("missing style: {name}"))?;
    style_prefix(def)
}

pub(crate) fn style_prefix(def: &str) -> Result<String, String> {
    let modifiers = [
        (["bold", "b"], "1"),
        (["dim", "d"], "2"),
        (["italic", "i"], "3"),
        (["underline", "u"], "4"),
        (["blink", ""], "5"),
        (["blink2", ""], "6"),
        (["reverse", "r"], "7"),
        (["conceal", "c"], "8"),
        (["strike", "s"], "9"),
        (["underline2", "uu"], "21"),
        (["frame", ""], "51"),
        (["encircle", ""], "52"),
        (["overline", "o"], "53"),
    ];
    let mut active = [false; 13];
    let mut foreground = None;
    let mut background = None;
    let mut link = None;
    let mut parts = def.split_whitespace();
    while let Some(part) = parts.next() {
        let part = part.to_ascii_lowercase();
        match part.as_str() {
            "none" => {}
            "not" => {
                let next = parts
                    .next()
                    .ok_or("expected style attribute after not")?
                    .to_ascii_lowercase();
                let i = modifiers
                    .iter()
                    .position(|(names, _)| names.contains(&next.as_str()))
                    .ok_or("unrecognized negative style attribute")?;
                active[i] = false;
            }
            "on" => {
                background = sgr_color(
                    parts.next().ok_or("expected background color after on")?,
                    true,
                )?
            }
            "link" => link = Some(parts.next().ok_or("expected link after link")?),
            other => {
                if let Some(i) = modifiers
                    .iter()
                    .position(|(names, _)| names.contains(&other))
                {
                    active[i] = true;
                } else {
                    foreground = sgr_color(other, false)?;
                }
            }
        }
    }
    let mut codes = modifiers
        .iter()
        .enumerate()
        .filter(|(i, _)| active[*i])
        .map(|(_, (_, code))| (*code).to_owned())
        .collect::<Vec<_>>();
    codes.extend(foreground);
    codes.extend(background);
    let mut sgr = if codes.is_empty() {
        String::new()
    } else {
        format!("\x1b[{}m", codes.join(";"))
    };
    if let Some(url) = link {
        sgr = format!("\x1b]8;;{url}\x1b\\{sgr}");
    }
    Ok(sgr)
}

/// Parse the prompt-toolkit subset stored under terminal_styles, preserving
/// inheritance and explicit default colors instead of approximating with gray.
pub fn terminal_style(definition: &str) -> ratatui::style::Style {
    use ratatui::style::{Color, Modifier, Style};
    let color = |name: &str| {
        if matches!(name, "default" | "ansidefault") {
            return Some(Color::Reset);
        }
        let ansi = [
            "ansiblack",
            "ansired",
            "ansigreen",
            "ansiyellow",
            "ansiblue",
            "ansimagenta",
            "ansicyan",
            "ansigray",
            "ansibrightblack",
            "ansibrightred",
            "ansibrightgreen",
            "ansibrightyellow",
            "ansibrightblue",
            "ansibrightmagenta",
            "ansibrightcyan",
            "ansiwhite",
        ];
        ansi.iter()
            .position(|&a| a == name)
            .map(|idx| Color::Indexed(idx as u8))
            .or_else(|| name.parse().ok())
            .or_else(|| rgb(name).map(|[r, g, b]| Color::Rgb(r, g, b)))
    };
    let mut style = if definition
        .split_whitespace()
        .any(|token| token == "noinherit")
    {
        Style::reset()
    } else {
        Style::default()
    };
    for token in definition.split_whitespace() {
        let modifier = match token.trim_start_matches("no") {
            "bold" => Modifier::BOLD,
            "dim" => Modifier::DIM,
            "italic" => Modifier::ITALIC,
            "underline" => Modifier::UNDERLINED,
            "blink" => Modifier::SLOW_BLINK,
            "reverse" => Modifier::REVERSED,
            "hidden" => Modifier::HIDDEN,
            "strike" => Modifier::CROSSED_OUT,
            _ => Modifier::empty(),
        };
        if !modifier.is_empty() {
            if token.starts_with("no") {
                style = style.remove_modifier(modifier);
            } else {
                style = style.add_modifier(modifier);
            }
        } else if let Some(bg) = token.strip_prefix("bg:").and_then(color) {
            style = style.bg(bg);
        } else if let Some(fg) = color(token.strip_prefix("fg:").unwrap_or(token)) {
            style = style.fg(fg);
        }
    }
    style
}

/// An individual terminal class including its dotted parents, in the same
/// order as prompt-toolkit's class/style expansion.
pub fn terminal_class(
    styles: &Value,
    name: &str,
    fallback: ratatui::style::Style,
) -> ratatui::style::Style {
    let get = |key| styles.get(key).and_then(Value::as_str);
    let mut style = None::<ratatui::style::Style>;
    for key in name
        .match_indices('.')
        .map(|(i, _)| &name[..i])
        .chain(std::iter::once(name))
    {
        if let Some(definition) = get(key) {
            let rule = terminal_style(definition);
            style = Some(style.map_or(rule, |base| base.patch(rule)));
        }
    }
    style.unwrap_or(fallback)
}

pub fn set_theme(name: &str, variant: &str, settings: &dyn SettingsPort) -> Result<(), String> {
    let extend = if name.starts_with("themes/") {
        format!("{name}.toml")
    } else {
        format!("builtin:themes/{name}.toml")
    };
    settings.set_values(Map::from_iter([
        ("extend".into(), extend.into()),
        ("variant".into(), variant.into()),
    ]))
}

pub fn get_active_theme_name(settings: &dyn SettingsPort) -> Result<String, String> {
    let v = settings.get("extend", Value::Null);
    let s = v.as_str().ok_or("missing theme reference")?;
    let s = s.strip_prefix("builtin:themes/").unwrap_or(s);
    Ok(s.strip_suffix(".toml").unwrap_or(s).into())
}

pub fn get_active_variant(settings: &dyn SettingsPort) -> Value {
    settings.get("variant", "dark".into())
}

pub fn list_themes(settings: &dyn SettingsPort) -> Result<Vec<Value>, String> {
    let v = settings.get("ui.themes", Value::Null);
    // Theme maps iterate in insertion order. Bundled and per-user appearance
    // documents share one catalog; neither is an array.
    match v {
        Value::Object(themes) => Ok(themes
            .into_iter()
            .map(|(name, _)| Value::String(name))
            .collect()),
        Value::Array(names) => Ok(names),
        _ => Err("missing theme catalog".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn startup_colors_use_rich_not_prompt_palette() {
        assert_eq!(rich_palette([46, 111, 115], ColorDepth::Ansi256), 24);
        assert_eq!(rich_palette([234, 220, 200], ColorDepth::Ansi256), 188);
        assert_eq!(rich_palette([128, 128, 128], ColorDepth::Ansi256), 244);
        assert_eq!(rich_palette([249, 153, 80], ColorDepth::Ansi16), 9);
    }
    #[test]
    fn rgb_and_style_prefix_keep_ansi_attributes() {
        assert_eq!(ansi_24bit("#122334").unwrap(), "38;2;18;35;52");
        assert_eq!(
            style_prefix("bold #122334 on blue").unwrap(),
            "\x1b[1;38;2;18;35;52;44m"
        );
        assert_eq!(style_prefix("bold not bold").unwrap(), "");
    }
}
