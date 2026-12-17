//! Context-preserving syntax highlighting. Translate syntect's embedded
//! TextMate scopes to the token roles stored by the original UI themes.
use super::configuration::legacy_read::current_ui_settings;
use crate::{core::ports::settings::SettingsPort, infrastructure::configuration::ui::rgb};
use ratatui::{
    style::{Color, Style, Stylize},
    text::{Line, Span},
};
use serde_json::Value;
use std::{
    collections::{HashMap, VecDeque},
    sync::{Arc, LazyLock, Mutex},
};
use syntect::parsing::{ParseState, Scope, ScopeStack, SyntaxSet};

pub static EXT_LEXER_MAP: LazyLock<HashMap<&'static str, &'static str>> = LazyLock::new(|| {
    HashMap::from([
        ("py", "python"),
        ("js", "javascript"),
        ("ts", "typescript"),
        ("json", "json"),
        ("yaml", "yaml"),
        ("yml", "yaml"),
        ("toml", "toml"),
        ("xml", "xml"),
        ("html", "html"),
        ("htm", "html"),
        ("css", "css"),
        ("sh", "bash"),
        ("bash", "bash"),
        ("rs", "rust"),
        ("go", "go"),
        ("rb", "ruby"),
        ("cpp", "cpp"),
        ("c", "c"),
        ("h", "c"),
        ("hpp", "cpp"),
        ("java", "java"),
        ("kt", "kotlin"),
        ("sql", "sql"),
        ("md", "markdown"),
        ("conf", "ini"),
        ("cfg", "ini"),
        ("ini", "ini"),
        ("env", "bash"),
        ("dockerfile", "docker"),
        ("tsx", "typescript"),
        ("jsx", "javascript"),
        ("vue", "vue"),
        ("svelte", "html"),
        ("scss", "scss"),
        ("less", "less"),
        ("lua", "lua"),
        ("php", "php"),
        ("swift", "swift"),
        ("r", "r"),
        ("pl", "perl"),
        ("tf", "terraform"),
        ("hcl", "terraform"),
        ("zig", "zig"),
        ("nim", "nim"),
        ("dart", "dart"),
    ])
});
static GRAMMARS: LazyLock<SyntaxSet> = LazyLock::new(SyntaxSet::load_defaults_newlines);
#[derive(Debug)]
pub struct SyntaxTheme {
    pub background: String,
    pub highlight: String,
    pub tokens: HashMap<String, Style>,
}
type ThemeCache = VecDeque<(String, Arc<SyntaxTheme>)>;
static THEMES: LazyLock<Mutex<ThemeCache>> = LazyLock::new(Mutex::default);
fn parse_color(s: &str) -> Option<Color> {
    rgb(s)
        .map(|[r, g, b]| Color::Rgb(r, g, b))
        .or_else(|| s.parse().ok())
}
fn parse_style(s: &str) -> Style {
    let mut style = Style::default();
    for word in s.split_whitespace() {
        style = match word {
            "bold" => style.bold(),
            "italic" => style.italic(),
            "underline" => style.underlined(),
            "nobold" => style.not_bold(),
            "noitalic" => style.not_italic(),
            _ if word.starts_with("bg:") => parse_color(&word[3..])
                .map(|c| style.bg(c))
                .unwrap_or(style),
            _ => parse_color(word).map(|c| style.fg(c)).unwrap_or(style),
        }
    }
    style
}
pub fn syntax_theme_for(settings: &dyn SettingsPort) -> Arc<SyntaxTheme> {
    theme_from_config(&settings.get("syntax", Value::Null))
}
fn theme_from_config(config: &Value) -> Arc<SyntaxTheme> {
    let mut tokens = config["tokens"]
        .as_object()
        .into_iter()
        .flatten()
        .filter_map(|(k, v)| v.as_str().map(|s| (k.as_str(), s)))
        .collect::<Vec<_>>();
    tokens.sort_unstable();
    let background = config["background"].as_str().unwrap_or_default();
    let highlight = config["highlight"].as_str().unwrap_or_default();
    let signature = serde_json::to_string(&(background, highlight, &tokens)).unwrap_or_default();
    let mut cache = THEMES.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(index) = cache.iter().position(|p| p.0 == signature) {
        let pair = cache.remove(index).unwrap();
        let theme = Arc::clone(&pair.1);
        cache.push_back(pair);
        return theme;
    }
    let theme = Arc::new(SyntaxTheme {
        background: background.into(),
        highlight: highlight.into(),
        tokens: tokens
            .into_iter()
            .map(|(name, value)| (name.into(), parse_style(value)))
            .collect(),
    });
    cache.push_back((signature, Arc::clone(&theme)));
    if cache.len() > 24 {
        cache.pop_front();
    }
    theme
}
pub fn syntax_theme() -> Arc<SyntaxTheme> {
    syntax_theme_for(current_ui_settings().as_ref())
}

fn token_name(scope: &str) -> Option<&'static str> {
    Some(if scope.starts_with("comment") {
        "Token.Comment"
    } else if scope.starts_with("constant.character.escape") {
        "Token.Literal.String.Escape"
    } else if scope.starts_with("string") || scope.starts_with("punctuation.definition.string.") {
        "Token.Literal.String"
    } else if scope.starts_with("keyword.operator") {
        "Token.Operator"
    } else if scope.starts_with("keyword") || scope.starts_with("storage.") {
        "Token.Keyword"
    } else if scope.starts_with("entity.name.function") || scope.starts_with("variable.function") {
        "Token.Name.Function"
    } else if scope.starts_with("entity.name.class") || scope.starts_with("entity.name.type") {
        "Token.Name.Class"
    } else if scope.starts_with("entity.name.tag") {
        "Token.Name.Tag"
    } else if scope.starts_with("entity.other.attribute-name") {
        "Token.Name.Attribute"
    } else if scope.starts_with("meta.annotation") || scope.contains("decorator") {
        "Token.Name.Decorator"
    } else if scope.starts_with("support.") {
        "Token.Name.Builtin"
    } else if scope.starts_with("constant.language") {
        "Token.Name.Constant"
    } else if scope.starts_with("constant.") {
        "Token.Literal"
    } else if scope.starts_with("markup.inserted") {
        "Token.Generic.Inserted"
    } else if scope.starts_with("markup.deleted") {
        "Token.Generic.Deleted"
    } else if scope.starts_with("markup.bold") {
        "Token.Generic.Strong"
    } else if scope.starts_with("markup.italic") {
        "Token.Generic.Emph"
    } else if scope.starts_with("markup.heading") {
        "Token.Generic.Subheading"
    } else if scope.starts_with("invalid.") {
        "Token.Error"
    } else if scope.starts_with("punctuation.") {
        "Token.Punctuation"
    } else {
        return None;
    })
}
impl SyntaxTheme {
    fn style(&self, stack: &ScopeStack, primary_heading: bool) -> Style {
        let mut style = self.tokens.get("Token").copied().unwrap_or_default();
        for scope in &stack.scopes {
            let name = scope.to_string();
            // MarkdownLexer assigns one Heading token, including the '#',
            // to H1 and Subheading to H2–H6. Use grammar scopes here so
            // literal hashes inside code blocks remain untouched.
            if primary_heading
                && (name.starts_with("markup.heading")
                    || name.starts_with("punctuation.definition.heading"))
            {
                return self
                    .tokens
                    .get("Token.Generic.Heading")
                    .copied()
                    .unwrap_or(style);
            }
            if let Some(token) = token_name(&name) {
                if let Some(s) = self.tokens.get(token) {
                    style = style.patch(*s)
                }
            }
        }
        style
    }
}
/// The syntect HTML grammar already retains open <script> and <style> scopes
/// across lines, including when a preview ends before a closing tag.
pub struct HtmlContextLexer;
impl HtmlContextLexer {
    pub fn highlight(
        lines: &[String],
        prefix: &str,
        suffix: &str,
        settings: &dyn SettingsPort,
    ) -> Result<Vec<Line<'static>>, String> {
        highlight_lines_for(lines, "html", prefix, suffix, settings)
    }
}
pub fn highlight_lines(
    lines: &[String],
    lexer: &str,
    prefix: &str,
    suffix: &str,
) -> Result<Vec<Line<'static>>, String> {
    highlight_lines_for(lines, lexer, prefix, suffix, current_ui_settings().as_ref())
}
pub fn highlight_lines_for(
    lines: &[String],
    lexer: &str,
    prefix: &str,
    suffix: &str,
    settings: &dyn SettingsPort,
) -> Result<Vec<Line<'static>>, String> {
    highlight(
        lines,
        lexer,
        prefix,
        suffix,
        || syntax_theme_for(settings),
        None,
    )
}

struct HighlightFrame {
    lexer: String,
    theme: Arc<SyntaxTheme>,
    source: String,
    rows: Vec<Line<'static>>,
    checkpoint: (ParseState, ScopeStack),
}

pub(super) fn markdown_highlight(
    lines: &[String],
    lexer: &str,
    config: &Value,
) -> Result<Vec<Line<'static>>, String> {
    thread_local! {static FRAME: std::cell::RefCell<Option<HighlightFrame>> = const {std::cell::RefCell::new(None)};}
    let mut previous = FRAME.take();
    let result = highlight(
        lines,
        lexer,
        "",
        "",
        || theme_from_config(config),
        Some(&mut previous),
    );
    FRAME.set(previous);
    result
}

fn highlight(
    lines: &[String],
    lexer: &str,
    prefix: &str,
    suffix: &str,
    theme: impl FnOnce() -> Arc<SyntaxTheme>,
    mut cache: Option<&mut Option<HighlightFrame>>,
) -> Result<Vec<Line<'static>>, String> {
    if lines.is_empty() {
        return Ok(vec![]);
    }
    if lexer == "text" {
        return Ok(lines.iter().cloned().map(Line::from).collect());
    }
    let fallback = match lexer {
        "typescript" => "js",
        "vue" => "html",
        "scss" | "less" => "css",
        "bash" => "sh",
        "toml" => "ini",
        "cpp" => "cpp",
        "kotlin" => "java",
        "ini" => "ini",
        "docker" => "sh",
        other => other,
    };
    let grammar = GRAMMARS
        .find_syntax_by_token(lexer)
        .or_else(|| GRAMMARS.find_syntax_by_token(fallback))
        .or_else(|| GRAMMARS.find_syntax_by_extension(fallback))
        .ok_or_else(|| format!("No syntax definition for {lexer:?}"))?;
    let mut parser = ParseState::new(grammar);
    let mut stack = ScopeStack::new();
    let theme = theme();
    let source = lines.join("\n");
    let code = if prefix.is_empty() && suffix.is_empty() {
        std::borrow::Cow::Borrowed(source.as_str())
    } else {
        std::borrow::Cow::Owned(format!("{prefix}{source}{suffix}"))
    };
    let mut out = Vec::new();
    let mut start = 0;
    if source.len() > 65536 || lines.len() > 2048 {
        cache = None;
    }
    if let Some(slot) = cache.as_deref_mut() {
        if let Some(frame) = slot
            .as_ref()
            .filter(|f| f.lexer == lexer && Arc::ptr_eq(&f.theme, &theme))
        {
            if source == frame.source {
                return Ok(frame.rows.clone());
            }
            if let Some(end) = frame.source.rfind('\n') {
                if source.starts_with(&frame.source[..=end]) {
                    // The prefix is sealed; move its spans and parser state instead
                    // of cloning all tokens twice. Never retain a partial frame
                    // if parsing the newly received tail fails.
                    let frame = slot.take().expect("checked above");
                    start = end + 1;
                    (parser, stack) = frame.checkpoint;
                    out = frame.rows;
                    out.pop();
                }
            }
        }
    }
    let mut row = out.len();
    out.resize(lines.len(), Line::default());
    let mut checkpoint = None;
    // Syntect stores interned scope IDs. Formatting each ID acquires a global
    // lock and allocates a string. Resolve repeated stacks once per invocation,
    // bounded even for deeply nested or heterogeneous code. H1 has its own role.
    let mut resolved = HashMap::<Vec<Scope>, Style>::new();
    for line in code[start..].split_inclusive('\n') {
        if cache.is_some() && !line.ends_with('\n') {
            checkpoint = Some((parser.clone(), stack.clone()));
        }
        let ops = parser
            .parse_line(line, &GRAMMARS)
            .map_err(|e| e.to_string())?;
        let from = prefix.len().saturating_sub(start);
        let to = (prefix.len() + source.len())
            .saturating_sub(start)
            .min(line.strip_suffix('\n').unwrap_or(line).len());
        let primary_heading = lexer == "markdown" && line.starts_with("# ");
        let mut append = |a: usize, b: usize, scopes: &ScopeStack| {
            let left = a.max(from);
            let right = b.min(to);
            if left < right && row < out.len() {
                let style = if primary_heading || scopes.scopes.len() > 32 {
                    theme.style(scopes, primary_heading)
                } else if let Some(style) = resolved.get(scopes.scopes.as_slice()) {
                    *style
                } else {
                    let style = theme.style(scopes, false);
                    if resolved.len() < 512 {
                        resolved.insert(scopes.scopes.clone(), style);
                    }
                    style
                };
                out[row].push_span(Span::styled(line[left..right].to_owned(), style));
            }
        };
        let mut cursor = 0;
        for (edge, action) in ops {
            append(cursor, edge, &stack);
            stack.apply(&action).map_err(|e| e.to_string())?;
            cursor = edge;
        }
        append(cursor, line.len(), &stack);
        start += line.len();
        if line.ends_with('\n') && start > prefix.len() && start <= prefix.len() + source.len() {
            row += 1
        }
    }
    if let Some(cache) = cache {
        if out.iter().map(|line| line.spans.len()).sum::<usize>() <= 8192 {
            *cache = Some(HighlightFrame {
                lexer: lexer.into(),
                theme,
                source,
                rows: out.clone(),
                checkpoint: checkpoint.unwrap_or((parser, stack)),
            });
        }
    }
    Ok(out)
}

#[cfg(test)]
mod markdown_styles {
    use super::*;

    #[test]
    fn streamed_prefix_and_rewrites_keep_the_same_scope_styles_as_a_fresh_parse() {
        let config = serde_json::json!({"tokens":{
            "Token.Comment":"italic", "Token.Keyword":"bold",
            "Token.Literal.String":"red", "Token.Literal":"blue"
        }});
        for source in [
            "/* open\n",
            "/* open\ncomment",
            "/* open\ncomment */ let x = 1;\n",
            "/* open\ncomment */ let x = 1;\nlet y = \"β\";",
            "/* open\ncomment */ let x = 1;\nlet y = \"new\";",
            "// rewritten\nlet z = 2;",
        ] {
            let lines = source.split('\n').map(str::to_owned).collect::<Vec<_>>();
            let streamed = markdown_highlight(&lines, "rust", &config).unwrap();
            let fresh =
                highlight(&lines, "rust", "", "", || theme_from_config(&config), None).unwrap();
            assert_eq!(streamed, fresh, "{source:?}");
            assert_eq!(
                streamed.iter().map(ToString::to_string).collect::<Vec<_>>(),
                lines
            );
        }
    }

    #[test]
    fn primary_heading_uses_heading_token_and_other_levels_use_subheading() {
        let mut stack = ScopeStack::new();
        stack.push("markup.heading.markdown".parse().unwrap());
        let heading = Style::default().fg(Color::Green);
        let secondary = Style::default().fg(Color::Blue);
        let theme = SyntaxTheme {
            background: String::new(),
            highlight: String::new(),
            tokens: HashMap::from([
                ("Token.Punctuation".into(), Style::default().fg(Color::Red)),
                ("Token.Generic.Heading".into(), heading),
                ("Token.Generic.Subheading".into(), secondary),
            ]),
        };
        assert_eq!(theme.style(&stack, true), heading);
        assert_eq!(theme.style(&stack, false), secondary);
        stack.push("punctuation.definition.heading.markdown".parse().unwrap());
        assert_eq!(theme.style(&stack, true), heading);
    }
}
