use unicode_general_category::{get_general_category, GeneralCategory::DecimalNumber};
use unicode_normalization::UnicodeNormalization;
use unicode_width::UnicodeWidthStr;

const EQUATION_ROWS: &[&str] = &[
    "aligned",
    "align",
    "align*",
    "split",
    "gathered",
    "gather",
    "gather*",
    "multline",
    "multline*",
];

fn delimiters(name: &str) -> Option<(&str, &str)> {
    Some(match name {
        "matrix" | "smallmatrix" | "array" => ("", ""),
        "pmatrix" | "psmallmatrix" => ("(⎛⎜⎝", ")⎞⎟⎠"),
        "bmatrix" | "bsmallmatrix" => ("[⎡⎢⎣", "]⎤⎥⎦"),
        "Bmatrix" => ("{⎧⎪⎩", "}⎫⎪⎭"),
        "cases" => ("{⎧⎪⎩", ""),
        "vmatrix" => ("||||", "||||"),
        "Vmatrix" => ("‖‖‖‖", "‖‖‖‖"),
        name if EQUATION_ROWS.contains(&name) => ("", ""),
        _ => return None,
    })
}

fn script(marker: char, value: &str) -> String {
    let (keys, chars) = if marker == '^' {
        (
            "0123456789+-=()abcdefghijklmnoprstuvwxyzT𝖳",
            "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᵀᵀ",
        )
    } else {
        (
            "0123456789+-=()aeioxhjklmnpst",
            "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑᵢₒₓₕⱼₖₗₘₙₚₛₜ",
        )
    };
    if !value.is_empty() {
        if let Some(result) = value
            .chars()
            .map(|ch| {
                keys.chars()
                    .position(|k| k == ch)
                    .and_then(|i| chars.chars().nth(i))
            })
            .collect::<Option<String>>()
        {
            return result;
        }
    }
    format!("{marker}{{{value}}}")
}

fn matrix(name: &str, rows: Vec<Vec<String>>) -> Option<String> {
    let (left, right) = delimiters(name)?;
    let mut lines = Vec::new();
    for row in rows {
        let cells = row
            .iter()
            .map(|s| s.lines().collect::<Vec<_>>())
            .collect::<Vec<_>>();
        let count = cells.iter().map(Vec::len).max().unwrap_or(0).max(1);
        for i in 0..count {
            lines.push(
                cells
                    .iter()
                    .map(|c| c.get(i).copied().unwrap_or_default().to_owned())
                    .collect::<Vec<_>>(),
            );
        }
    }
    let columns = lines.iter().map(Vec::len).max().unwrap_or_default();
    let widths = (0..columns)
        .map(|i| {
            lines
                .iter()
                .filter_map(|line| line.get(i).map(|v| v.width()))
                .max()
                .unwrap_or_default()
        })
        .collect::<Vec<_>>();
    let n = lines.len();
    let mut result = Vec::new();
    for (index, line) in lines.into_iter().enumerate() {
        let values = widths
            .iter()
            .enumerate()
            .map(|(i, &width)| {
                let value = line.get(i).map(String::as_str).unwrap_or_default();
                let padding = " ".repeat(width.saturating_sub(value.width()));
                if EQUATION_ROWS.contains(&name) && i % 2 == 1 {
                    format!("{value}{padding}")
                } else {
                    format!("{padding}{value}")
                }
            })
            .collect::<Vec<_>>();
        let mut content = values.join("  ");
        let part = if n == 1 {
            0
        } else if index == 0 {
            1
        } else if index + 1 == n {
            3
        } else {
            2
        };
        if let Some(open) = left.chars().nth(part) {
            content = format!("{open} {content}");
        }
        if let Some(close) = right.chars().nth(part) {
            content.push_str(&format!(" {close}"));
        }
        result.push(content.trim_end().to_owned());
    }
    Some(format!("\n{}\n", result.join("\n")))
}

struct Math<'a> {
    input: &'a str,
    pos: usize,
    depth: usize,
}
impl<'a> Math<'a> {
    fn new(input: &'a str) -> Self {
        Self {
            input,
            pos: 0,
            depth: 0,
        }
    }
    fn rest(&self) -> &'a str {
        &self.input[self.pos..]
    }
    fn peek(&self) -> Option<char> {
        self.rest().chars().next()
    }
    fn next(&mut self) -> Option<char> {
        let value = self.peek()?;
        self.pos += value.len_utf8();
        Some(value)
    }
    fn eat(&mut self, value: &str) -> bool {
        if self.rest().starts_with(value) {
            self.pos += value.len();
            true
        } else {
            false
        }
    }
    fn whitespace(&mut self) {
        while self.peek().is_some_and(char::is_whitespace) && !self.rest().starts_with("\n\n") {
            self.next();
        }
    }
    fn macro_name(&mut self) -> Option<&'a str> {
        let start = self.pos;
        let first = self.next()?;
        if first.is_alphabetic() {
            while self.peek().is_some_and(char::is_alphabetic) {
                self.next();
            }
        }
        let name = &self.input[start..self.pos];
        if first.is_alphabetic() {
            self.whitespace();
        }
        Some(name)
    }
    fn read_environment(&mut self, name: &str, in_math: bool) -> Option<String> {
        let closing = format!(r"\end{{{name}}}");
        if matches!(name, "equation" | "equation*" | "eqnarray" | "eqnarray*") {
            return self.equation(&closing, true);
        }
        delimiters(name)?;
        if name == "array" {
            self.argument(false, false)?;
        }
        let mut rows = Vec::new();
        let mut row = Vec::new();
        let mut cell = String::new();
        loop {
            if self.eat(&closing) {
                if !row.is_empty() || !cell.trim().is_empty() || rows.is_empty() {
                    row.push(cell.trim().to_owned());
                    rows.push(row);
                }
                return matrix(name, rows);
            }
            if self.eat("&") {
                row.push(cell.trim().to_owned());
                cell.clear();
            } else if self.eat(r"\\") {
                self.eat("*");
                self.optional(in_math)?;
                row.push(cell.trim().to_owned());
                rows.push(std::mem::take(&mut row));
                cell.clear();
            } else if !self.trivia(&mut cell) {
                cell.push_str(&self.atom(in_math, false)?);
            }
        }
    }
    fn optional(&mut self, in_math: bool) -> Option<()> {
        if self.eat("[") {
            self.read(in_math, Some("]"))?;
        }
        Some(())
    }
    fn equation(&mut self, close: &str, display: bool) -> Option<String> {
        let value = self.read(true, Some(close))?;
        let value = value.trim();
        if display {
            Some(format!("\n    {}\n", value.replace('\n', "\n    ")))
        } else {
            Some(value.to_owned())
        }
    }
    fn argument(&mut self, in_math: bool, restricted: bool) -> Option<String> {
        loop {
            self.whitespace();
            if !self.comment() {
                break;
            }
        }
        if self.eat("\n\n") {
            return Some(" ".into());
        }
        if self.eat("{") {
            self.read(in_math, Some("}"))
        } else if !restricted && self.eat("\\") {
            // A non-braced argument is one token, not a fully parsed macro.
            // Script arguments have their own math-alphabet exception.
            self.command(in_math, false, true)
        } else {
            self.atom(in_math, restricted)
        }
    }
    // End-of-line comments consume the newline and any indentation. Line breaks
    // generated by operators or matrices must not be folded as source spaces.
    fn comment(&mut self) -> bool {
        if !self.eat("%") {
            return false;
        }
        let Some(index) = self.rest().find('\n') else {
            self.pos = self.input.len();
            return true;
        };
        self.pos += index;
        // A paragraph break is its own token, even after a comment.
        if !self.rest().starts_with("\n\n") {
            self.pos += 1;
            while matches!(self.peek(), Some(' ' | '\t')) {
                self.next();
            }
        }
        true
    }
    fn trivia(&mut self, output: &mut String) -> bool {
        if self.comment() {
            return true;
        }
        if !matches!(self.peek(), Some(' ' | '\t' | '\r' | '\n')) {
            return false;
        }
        let start = self.pos;
        while matches!(self.peek(), Some(' ' | '\t' | '\r' | '\n')) {
            self.next();
        }
        let spaces = &self.input[start..self.pos];
        output.push_str(if spaces.contains('\n') { " " } else { spaces });
        true
    }
    fn read(&mut self, in_math: bool, close: Option<&str>) -> Option<String> {
        if self.depth >= 128 {
            return None;
        }
        self.depth += 1;
        let output = self.read_inner(in_math, close);
        self.depth -= 1;
        output
    }
    fn read_inner(&mut self, in_math: bool, close: Option<&str>) -> Option<String> {
        let mut output = String::new();
        loop {
            if self.rest().is_empty() {
                return close.is_none().then_some(output);
            }
            if close.is_some_and(|end| self.eat(end)) {
                return Some(output);
            }
            if !self.trivia(&mut output) {
                output.push_str(&self.atom(in_math, false)?);
            }
        }
    }
    fn atom(&mut self, in_math: bool, restricted: bool) -> Option<String> {
        let c = self.next()?;
        match c {
            '{' => self.read(in_math, Some("}")),
            '}' => None,
            '^' | '_' if !restricted => Some(script(c, &self.argument(in_math, true)?)),
            '^' | '_' if restricted => None,
            '\'' if in_math => Some(if self.eat("'") { "″" } else { "′" }.into()),
            '\'' if self.eat("'") => Some("”".into()),
            '`' if self.eat("`") => Some("“".into()),
            '-' if self.eat("--") => Some("—".into()),
            '-' if self.eat("-") => Some("–".into()),
            '!' if self.eat("`") => Some("¡".into()),
            '?' if self.eat("`") => Some("¿".into()),
            '~' => Some("\u{a0}".into()),
            '&' => Some("   ".into()),
            '$' if self.eat("$") => self.equation("$$", true),
            '$' => self.equation("$", false),
            '\\' => {
                if self.depth >= 128 {
                    return None;
                }
                self.depth += 1;
                let result = self.command(in_math, restricted, false);
                self.depth -= 1;
                result
            }
            c => Some(c.to_string()),
        }
    }
    fn command(&mut self, in_math: bool, restricted: bool, token_only: bool) -> Option<String> {
        let name = self.macro_name()?;
        let math = in_math;
        if token_only && matches!(name, "begin" | "(" | "[") {
            return None;
        }
        let arg = |p: &mut Self, math| {
            if token_only {
                Some(String::new())
            } else {
                p.argument(math, false)
            }
        };
        let command = match name {
            "(" if !restricted => return self.equation(r"\)", false),
            "[" if !restricted => return self.equation(r"\]", true),
            "begin" if !restricted => {
                let name = arg(self, false)?;
                return self.read_environment(&name, math);
            }
            "end" | "input" | "include" | "includegraphics" | "usepackage" | "newcommand"
            | "renewcommand" => return None,
            "frac" | "dfrac" | "tfrac" | "nicefrac" | "textfrac" if !restricted => {
                let top = arg(self, math)?;
                let top = top.trim();
                let bottom = arg(self, math)?;
                let bottom = bottom.trim();
                let atomic = |s: &str| !s.is_empty() && s.chars().all(char::is_alphanumeric);
                let top = if atomic(top) {
                    top.into()
                } else {
                    format!("({top})")
                };
                let bottom = if atomic(bottom)
                    && (bottom.chars().count() == 1
                        || bottom
                            .chars()
                            .all(|c| get_general_category(c) == DecimalNumber))
                {
                    bottom.into()
                } else {
                    format!("({bottom})")
                };
                let fraction = format!("{top}/{bottom}");
                return Some(
                    if self
                        .rest()
                        .trim_start()
                        .chars()
                        .next()
                        .is_some_and(|c| c.is_alphanumeric() || "^_{(".contains(c))
                    {
                        format!("({fraction})")
                    } else {
                        fraction
                    },
                );
            }
            "sqrt" if !restricted => {
                let degree = if !token_only && self.eat("[") {
                    self.read(math, Some("]"))?
                } else {
                    String::new()
                };
                let root = match degree.as_str() {
                    "" | "2" => "√".into(),
                    "3" => "∛".into(),
                    "4" => "∜".into(),
                    value => format!("{}√", script('^', value)),
                };
                return Some(format!("{root}({})", arg(self, math)?));
            }
            "binom" | "dbinom" | "tbinom" if !restricted => {
                return Some(format!("C({}, {})", arg(self, math)?, arg(self, math)?))
            }
            "overset" | "underset" | "stackrel" if !restricted => {
                let value = arg(self, math)?;
                let base = arg(self, math)?;
                let base = if base.chars().count() > 1 && !base.chars().all(char::is_alphanumeric) {
                    format!("({base})")
                } else {
                    base
                };
                return Some(base + &script(if name == "underset" { '_' } else { '^' }, &value));
            }
            "boxed" | "overbrace" | "underbrace" | "pmod" if !restricted => {
                let value = arg(self, math)?;
                return Some(match name {
                    "boxed" => format!("[{value}]"),
                    "pmod" => format!(" (mod {value})"),
                    _ => format!("{name}({value})"),
                });
            }
            "widehat" | "widetilde" | "overline" | "underline" | "overrightarrow"
            | "overleftarrow" | "overleftrightarrow"
                if !restricted =>
            {
                let mark = match name {
                    "widehat" => '\u{302}',
                    "widetilde" => '\u{303}',
                    "overline" => '\u{305}',
                    "underline" => '\u{332}',
                    "overrightarrow" => '\u{20d7}',
                    "overleftarrow" => '\u{20d6}',
                    _ => '\u{20e1}',
                };
                return Some(
                    arg(self, math)?
                        .chars()
                        .flat_map(|ch| [ch, mark])
                        .nfc()
                        .collect(),
                );
            }
            name if !restricted && accent(name).is_some() => {
                let mark = accent(name)?;
                if token_only {
                    return Some(format!(" {mark}"));
                }
                let value = arg(self, math)?;
                let mut out = String::new();
                // Standard accents compose each letter separately; the custom
                // wide variants above normalize the full annotated string.
                for ch in value.trim().chars() {
                    let ch = match ch {
                        'ı' => 'i',
                        'ȷ' => 'j',
                        _ => ch,
                    };
                    out.extend([ch, mark].into_iter().nfc());
                }
                return Some(out);
            }
            "left" | "right" | "middle" | "big" | "Big" | "bigg" | "Bigg" | "bigl" | "bigr"
            | "Bigl" | "Bigr" | "biggl" | "biggr" | "Biggl" | "Biggr"
                if !restricted =>
            {
                let delimiter = arg(self, math)?;
                return Some(if delimiter == "." {
                    String::new()
                } else {
                    delimiter
                });
            }
            "operatorname" if !restricted => {
                if !token_only {
                    self.eat("*");
                }
                return arg(self, math);
            }
            "mathrm" | "mathit" | "mathbf" | "mathsf" | "mathtt" | "mathcal" | "mathbb"
            | "mathfrak" | "mathscr" => {
                let value = arg(self, math)?;
                return Some(styled(name, &value));
            }
            "text" | "textrm" | "textsl" | "textbf" | "textit" | "textsc" if !restricted => {
                return arg(self, false)
            }
            "emph"
            | "overbracket"
            | "underbracket"
            | "overgroup"
            | "undergroup"
            | "overleftharpoon"
            | "overrightharpoon"
            | "underleftarrow"
            | "underrightarrow"
            | "underleftrightarrow"
            | "overlinesegment"
            | "underlinesegment"
            | "wideparen"
                if !restricted =>
            {
                return arg(self, math)
            }
            "bra" | "ket" | "braket" | "ketbra" | "url" if !restricted => {
                let first = arg(self, math)?;
                return Some(match name {
                    "bra" => format!("⟨{first}|"),
                    "ket" => format!("|{first}⟩"),
                    "braket" => format!("⟨{first}|{}⟩", arg(self, math)?),
                    "ketbra" => format!("|{first}⟩⟨{}|", arg(self, math)?),
                    _ => format!("<{first}>"),
                });
            }
            "hspace" | "vspace" if !restricted => {
                if !token_only {
                    self.eat("*");
                }
                arg(self, math)?;
                ""
            }
            "textcolor" | "colorbox" | "fcolorbox" | "texorpdfstring" if !restricted => {
                if name != "texorpdfstring" && !token_only {
                    self.optional(math)?;
                }
                arg(self, math)?;
                if name == "fcolorbox" {
                    if !token_only {
                        self.optional(math)?;
                    }
                    arg(self, math)?;
                }
                return arg(self, math);
            }
            "ref" | "cref" | "Cref" | "autoref" | "eqref" if !restricted => {
                arg(self, math)?;
                match name {
                    "eqref" => "(<ref>)",
                    "Cref" => "<Ref>",
                    _ => "<ref>",
                }
            }
            "cite" | "citep" | "citet" if !restricted => {
                if !token_only {
                    self.eat("*");
                    self.optional(math)?;
                    self.optional(math)?;
                }
                arg(self, math)?;
                "<cit.>"
            }
            "argmax" | "argmin" | "arg" | "sgn" | "det" | "dim" | "exp" | "sin" | "cos" | "tan"
            | "log" | "ln" | "lim" => {
                return Some(if self.peek().is_some_and(char::is_alphanumeric) {
                    format!("{name} ")
                } else {
                    name.into()
                })
            }
            "\\" if !restricted => {
                if !token_only {
                    self.eat("*");
                    self.optional(math)?;
                }
                "\n"
            }
            "displaystyle" | "textstyle" | "scriptstyle" | "scriptscriptstyle" | "limits"
            | "nolimits" | "!" => "",
            "bmod" | "mod" => " mod ",
            "colon" => ":",
            "prime" => "′",
            "today" => return Some(chrono::Local::now().format("%B %-d, %Y").to_string()),
            _ => symbol(name)?,
        };
        Some(command.into())
    }
}

fn accent(name: &str) -> Option<char> {
    Some(match name {
        "acute" | "'" => '\u{301}',
        "grave" | "`" => '\u{300}',
        "hat" | "^" => '\u{302}',
        "tilde" | "~" => '\u{303}',
        "=" => '\u{304}',
        "bar" => '\u{305}',
        "breve" | "u" => '\u{306}',
        "dot" | "." => '\u{307}',
        "ddot" | "\"" => '\u{308}',
        "r" => '\u{30a}',
        "H" => '\u{30b}',
        "check" | "v" => '\u{30c}',
        "d" => '\u{323}',
        "c" => '\u{327}',
        "k" => '\u{328}',
        "b" => '\u{331}',
        "not" => '\u{338}',
        "vec" => '\u{20d7}',
        _ => return None,
    })
}

// Unknown commands preserve the whole original expression, not just the command.
fn symbol(name: &str) -> Option<&'static str> {
    Some(match name {
        " " | "," | ":" | ";" => " ",
        "!" => "",
        "#" => "#",
        "$" | "textdollar" => "$",
        "%" => "%",
        "&" => "&",
        "-" => "\u{ad}",
        "AA" => "Å",
        "AE" => "Æ",
        "Alpha" => "Α",
        "Angle" => "⦜",
        "Beta" => "Β",
        "Bumpeq" => "≎",
        "CYRA" => "А",
        "CYRABHCH" => "Ҽ",
        "CYRABHCHDSC" => "Ҿ",
        "CYRABHDZE" => "Ӡ",
        "CYRABHHA" => "Ҩ",
        "CYRAE" => "Ӕ",
        "CYRB" => "Б",
        "CYRBYUS" => "Ѫ",
        "CYRC" => "Ц",
        "CYRCH" => "Ч",
        "CYRCHLDSC" => "Ӌ",
        "CYRCHRDSC" => "Ҷ",
        "CYRCHVCRS" => "Ҹ",
        "CYRD" => "Д",
        "CYRDJE" => "Ђ",
        "CYRDZE" => "Ѕ",
        "CYRDZHE" => "Џ",
        "CYRE" => "Е",
        "CYREREV" => "Э",
        "CYRERY" => "Ы",
        "CYRF" => "Ф",
        "CYRFITA" => "Ѳ",
        "CYRG" => "Г",
        "CYRGDSC" => "Ӷ",
        "CYRGDSCHCRS" => "Ӻ",
        "CYRGHCRS" => "Ғ",
        "CYRGHK" => "Ҕ",
        "CYRGUP" => "Ґ",
        "CYRH" => "Х",
        "CYRHDSC" => "Ҳ",
        "CYRHHCRS" => "Ӿ",
        "CYRHHK" => "Ӽ",
        "CYRHRDSN" => "Ъ",
        "CYRI" => "И",
        "CYRIE" => "Є",
        "CYRII" => "І",
        "CYRISHRT" => "Й",
        "CYRIZH" => "Ѵ",
        "CYRJE" => "Ј",
        "CYRK" => "К",
        "CYRKBEAK" => "Ҡ",
        "CYRKDSC" => "Қ",
        "CYRKHCRS" => "Ҟ",
        "CYRKHK" => "Ӄ",
        "CYRKVCRS" => "Ҝ",
        "CYRL" => "Л",
        "CYRLDSC" => "Ӆ",
        "CYRLJE" => "Љ",
        "CYRM" => "М",
        "CYRMDSC" => "Ӎ",
        "CYRN" => "Н",
        "CYRNDSC" => "Ң",
        "CYRNG" => "Ҥ",
        "CYRNHK" => "Ӈ",
        "CYRNJE" => "Њ",
        "CYRO" => "О",
        "CYROTLD" => "Ө",
        "CYRP" => "П",
        "CYRPHK" => "Ҧ",
        "CYRR" => "Р",
        "CYRRTICK" => "Ҏ",
        "CYRS" => "С",
        "CYRSCHWA" => "Ә",
        "CYRSDSC" => "Ҫ",
        "CYRSEMISFTSN" => "Ҍ",
        "CYRSFTSN" => "Ь",
        "CYRSH" => "Ш",
        "CYRSHCH" => "Щ",
        "CYRSHHA" => "Һ",
        "CYRT" => "Т",
        "CYRTDSC" => "Ҭ",
        "CYRTETSE" => "Ҵ",
        "CYRTSHE" => "Ћ",
        "CYRU" => "У",
        "CYRUSHRT" => "Ў",
        "CYRV" => "В",
        "CYRY" => "Ү",
        "CYRYA" => "Я",
        "CYRYAT" => "Ѣ",
        "CYRYHCRS" => "Ұ",
        "CYRYI" => "Ї",
        "CYRYO" => "Ё",
        "CYRYU" => "Ю",
        "CYRZ" => "З",
        "CYRZDSC" => "Ҙ",
        "CYRZH" => "Ж",
        "CYRZHDSC" => "Җ",
        "CYRpalochka" => "Ӏ",
        "Cap" => "⋒",
        "Chi" => "Χ",
        "Colon" => "∷",
        "Cup" => "⋓",
        "DH" => "Ð",
        "DJ" => "Đ",
        "Delta" => "Δ",
        "Digamma" => "Ϝ",
        "DownArrowBar" => "⤓",
        "DownArrowUpArrow" => "⇵",
        "DownLeftRightVector" => "⥐",
        "DownLeftTeeVector" => "⥞",
        "DownLeftVectorBar" => "⥖",
        "DownRightTeeVector" => "⥟",
        "DownRightVectorBar" => "⥗",
        "Downarrow" => "⇓",
        "Epsilon" => "Ε",
        "Equal" => "⩵",
        "Eta" => "Η",
        "Gamma" => "Γ",
        "IJ" => "Ĳ",
        "Ident" | "id" => "𝕀",
        "Iota" => "Ι",
        "Kappa" => "Κ",
        "Koppa" => "Ϟ",
        "L" => "Ł",
        "Lambda" => "Λ",
        "LeftDownTeeVector" => "⥡",
        "LeftDownVectorBar" => "⥙",
        "LeftRightVector" => "⥎",
        "LeftTeeVector" => "⥚",
        "LeftTriangleBar" => "⧏",
        "LeftUpDownVector" => "⥑",
        "LeftUpTeeVector" => "⥠",
        "LeftUpVectorBar" => "⥘",
        "LeftVectorBar" => "⥒",
        "Leftarrow" => "⇐",
        "Leftrightarrow" => "⇔",
        "Lleftarrow" => "⇚",
        "Longleftarrow" => "⟸",
        "Longleftrightarrow" => "⟺",
        "Longrightarrow" => "⟹",
        "Lsh" => "↰",
        "Mu" => "Μ",
        "NG" => "Ŋ",
        "NestedGreaterGreater" => "⪢",
        "NestedLessLess" => "⪡",
        "Nu" => "Ν",
        "O" => "Ø",
        "OE" => "Œ",
        "Omega" => "Ω",
        "Omicron" => "Ο",
        "Phi" => "Φ",
        "Pi" => "Π",
        "Psi" => "Ψ",
        "ReverseUpEquilibrium" => "⥯",
        "Rho" => "Ρ",
        "RightDownTeeVector" => "⥝",
        "RightDownVectorBar" => "⥕",
        "RightTeeVector" => "⥛",
        "RightTriangleBar" => "⧐",
        "RightUpDownVector" => "⥏",
        "RightUpTeeVector" => "⥜",
        "RightUpVectorBar" => "⥔",
        "RightVectorBar" => "⥓",
        "Rightarrow" => "⇒",
        "RoundImplies" => "⥰",
        "Rrightarrow" => "⇛",
        "Rsh" => "↱",
        "RuleDelayed" => "⧴",
        "Sampi" => "Ϡ",
        "Sigma" => "Σ",
        "Stigma" => "Ϛ",
        "Subset" => "⋐",
        "Supset" => "⋑",
        "TH" => "Þ",
        "Tau" => "Τ",
        "Theta" => "Θ",
        "UpArrowBar" => "⤒",
        "UpEquilibrium" => "⥮",
        "Uparrow" => "⇑",
        "Updownarrow" => "⇕",
        "Upsilon" => "Υ",
        "VDash" => "⊫",
        "Vdash" => "⊩",
        "Vert" | "lVert" | "rVert" => "‖",
        "Vvdash" => "⊪",
        "Xi" => "Ξ",
        "Zeta" => "Ζ",
        "_" => "_",
        "aa" => "å",
        "ae" => "æ",
        "aleph" => "ℵ",
        "allequal" => "≌",
        "alpha" => "α",
        "amalg" => "⨿",
        "angle" => "∠",
        "approx" => "≈",
        "approxeq" => "≊",
        "approxnotequal" => "≆",
        "aquarius" => "♒",
        "arccos" => "arccos",
        "arccosh" => "arccosh",
        "arcsin" => "arcsin",
        "arcsinh" => "arcsinh",
        "arctan" => "arctan",
        "arctanh" => "arctanh",
        "aries" => "♈",
        "arrowwaveleft" => "↜",
        "arrowwaveright" => "↝",
        "ast" => "∗",
        "asymp" => "≍",
        "backepsilon" => "϶",
        "backprime" => "‵",
        "backsim" => "∽",
        "backsimeq" => "⋍",
        "backslash" | "textbackslash" => "\\",
        "barwedge" => "⌅",
        "because" => "∵",
        "beta" => "β",
        "beth" => "ℶ",
        "between" => "≬",
        "bigcap" => "⋂",
        "bigcirc" | "textbigcircle" => "◯",
        "bigcup" => "⋃",
        "bigoplus" | "oplus" => "⊕",
        "bigotimes" | "otimes" => "⊗",
        "bigtriangledown" => "▽",
        "bigtriangleup" => "△",
        "bigvee" => "⋁",
        "bigwedge" => "⋀",
        "blacklozenge" => "⧫",
        "blacksquare" => "▪",
        "blacktriangle" => "▴",
        "blacktriangledown" => "▾",
        "blacktriangleleft" => "◂",
        "blacktriangleright" => "▸",
        "bowtie" => "⋈",
        "boxdot" => "⊡",
        "boxminus" => "⊟",
        "boxplus" => "⊞",
        "boxtimes" => "⊠",
        "bullet" => "∙",
        "bumpeq" => "≏",
        "cancer" => "♋",
        "cap" => "∩",
        "capricornus" => "♑",
        "cdot" => "·",
        "cdots" => "⋯",
        "chi" => "χ",
        "circ" => "∘",
        "circeq" => "≗",
        "circlearrowleft" => "↺",
        "circlearrowright" => "↻",
        "circledS" => "Ⓢ",
        "circledast" => "⊛",
        "circledcirc" => "⊚",
        "circleddash" => "⊝",
        "clockoint" => "⨏",
        "clwintegral" => "∱",
        "complement" => "∁",
        "cong" => "≅",
        "coprod" => "∐",
        "cosh" => "cosh",
        "cup" => "∪",
        "curlyeqprec" => "⋞",
        "curlyeqsucc" => "⋟",
        "curlyvee" => "⋎",
        "curlywedge" => "⋏",
        "curvearrowleft" => "↶",
        "curvearrowright" => "↷",
        "cyra" => "а",
        "cyrabhch" => "ҽ",
        "cyrabhchdsc" => "ҿ",
        "cyrabhdze" => "ӡ",
        "cyrabhha" => "ҩ",
        "cyrae" => "ӕ",
        "cyrb" => "б",
        "cyrbyus" => "ѫ",
        "cyrc" => "ц",
        "cyrch" => "ч",
        "cyrchldsc" => "ӌ",
        "cyrchrdsc" => "ҷ",
        "cyrchvcrs" => "ҹ",
        "cyrd" => "д",
        "cyrdje" => "ђ",
        "cyrdze" => "ѕ",
        "cyrdzhe" => "џ",
        "cyre" => "е",
        "cyrerev" => "э",
        "cyrery" => "ы",
        "cyrf" => "ф",
        "cyrfita" => "ѳ",
        "cyrg" => "г",
        "cyrgdsc" => "ӷ",
        "cyrgdschcrs" => "ӻ",
        "cyrghcrs" => "ғ",
        "cyrghk" => "ҕ",
        "cyrgup" => "ґ",
        "cyrh" => "х",
        "cyrhdsc" => "ҳ",
        "cyrhhcrs" => "ӿ",
        "cyrhhk" => "ӽ",
        "cyrhrdsn" => "ъ",
        "cyri" => "и",
        "cyrie" => "є",
        "cyrii" => "і",
        "cyrishrt" => "й",
        "cyrizh" => "ѵ",
        "cyrje" => "ј",
        "cyrk" => "к",
        "cyrkbeak" => "ҡ",
        "cyrkdsc" => "қ",
        "cyrkhcrs" => "ҟ",
        "cyrkhk" => "ӄ",
        "cyrkvcrs" => "ҝ",
        "cyrl" => "л",
        "cyrldsc" => "ӆ",
        "cyrlje" => "љ",
        "cyrm" => "м",
        "cyrmdsc" => "ӎ",
        "cyrn" => "н",
        "cyrndsc" => "ң",
        "cyrng" => "ҥ",
        "cyrnhk" => "ӈ",
        "cyrnje" => "њ",
        "cyro" => "о",
        "cyrotld" => "ө",
        "cyrp" => "п",
        "cyrphk" => "ҧ",
        "cyrr" => "р",
        "cyrrtick" => "ҏ",
        "cyrs" => "с",
        "cyrschwa" => "ә",
        "cyrsdsc" => "ҫ",
        "cyrsemisftsn" => "ҍ",
        "cyrsftsn" => "ь",
        "cyrsh" => "ш",
        "cyrshch" => "щ",
        "cyrshha" => "һ",
        "cyrt" => "т",
        "cyrtdsc" => "ҭ",
        "cyrtetse" => "ҵ",
        "cyrtshe" => "ћ",
        "cyru" => "у",
        "cyrushrt" => "ў",
        "cyrv" => "в",
        "cyry" => "ү",
        "cyrya" => "я",
        "cyryat" => "ѣ",
        "cyryhcrs" => "ұ",
        "cyryi" => "ї",
        "cyryo" => "ё",
        "cyryu" => "ю",
        "cyrz" => "з",
        "cyrzdsc" => "ҙ",
        "cyrzh" => "ж",
        "cyrzhdsc" => "җ",
        "dag" | "dagger" | "textdagger" => "†",
        "daleth" => "ℸ",
        "dashv" => "⊣",
        "dblarrowupdown" => "⇅",
        "ddddot" => "⃜",
        "dddot" => "⃛",
        "ddots" | "downslopeellipsis" => "⋱",
        "delta" => "δ",
        "dh" => "ð",
        "diagup" => "╱",
        "diamond" => "♢",
        "digamma" => "ϝ",
        "div" | "textdiv" => "÷",
        "divideontimes" => "⋇",
        "dj" => "đ",
        "doteq" => "≐",
        "doteqdot" => "≑",
        "dotplus" => "∔",
        "dots" | "dotsb" | "dotsc" | "dotsi" | "dotsm" | "dotso" | "ldots" | "textellipsis" => "…",
        "downarrow" | "textdownarrow" => "↓",
        "downdownarrows" => "⇊",
        "downharpoonleft" => "⇃",
        "downharpoonright" => "⇂",
        "eighthnote" | "textmusicalnote" => "♪",
        "ell" => "ℓ",
        "emptyset" | "varnothing" => "∅",
        "enskip" => "\u{2002}",
        "epsilon" => "ϵ",
        "eqcirc" => "≖",
        "eqslantgtr" => "⪖",
        "eqslantless" => "⪕",
        "equiv" => "≡",
        "estimates" => "≙",
        "eta" => "η",
        "eth" => "ƪ",
        "exists" => "∃",
        "fallingdotseq" => "≒",
        "flat" => "♭",
        "forall" => "∀",
        "forcesextra" => "⊨",
        "frown" => "⌢",
        "gamma" => "γ",
        "ge" | "geq" => "≥",
        "gemini" => "♊",
        "geqq" => "≧",
        "geqslant" => "⩾",
        "gg" => "≫",
        "gimel" => "ℷ",
        "gnapprox" => "⪊",
        "gneq" => "⪈",
        "gneqq" => "≩",
        "gnsim" => "⋧",
        "greaterequivlnt" | "gtrsim" => "≳",
        "gtrapprox" => "⪆",
        "gtrdot" => "⋗",
        "gtreqless" => "⋛",
        "gtreqqless" => "⪌",
        "gtrless" => "≷",
        "guillemotleft" => "«",
        "guillemotright" => "»",
        "guilsinglleft" => "‹",
        "guilsinglright" => "›",
        "hbar" => "ħ",
        "hermitconjmatrix" => "⊹",
        "homothetic" => "∻",
        "hookleftarrow" => "↩",
        "hookrightarrow" => "↪",
        "hslash" => "ℏ",
        "i" => "ı",
        "iddots" | "udots" | "upslopeellipsis" => "⋰",
        "iiint" => "∭",
        "iint" => "∬",
        "ij" => "ĳ",
        "image" => "⊷",
        "in" => "∈",
        "inf" => "inf",
        "infty" => "∞",
        "int" => "∫",
        "intercal" => "⊺",
        "iota" => "ι",
        "j" => "ȷ",
        "jupiter" => "♃",
        "kappa" => "κ",
        "l" => "ł",
        "lambda" => "λ",
        "langle" => "⟨",
        "lazysinv" => "∾",
        "lbrace" | "{" => "{",
        "lceil" => "⌈",
        "le" | "leq" => "≤",
        "leftarrow" | "textleftarrow" => "←",
        "leftarrowtail" => "↢",
        "leftharpoondown" => "↽",
        "leftharpoonup" => "↼",
        "leftleftarrows" => "⇇",
        "leftrightarrow" => "↔",
        "leftrightarrows" => "⇆",
        "leftrightharpoons" => "⇋",
        "leftrightsquigarrow" => "↭",
        "leftthreetimes" => "⋋",
        "leo" => "♌",
        "leqq" => "≦",
        "leqslant" => "⩽",
        "lessapprox" => "⪅",
        "lessdot" => "⋖",
        "lesseqgtr" => "⋚",
        "lesseqqgtr" => "⪋",
        "lessequivlnt" | "lesssim" => "≲",
        "lessgtr" => "≶",
        "lfloor" => "⌊",
        "libra" => "♎",
        "liminf" => "lim inf",
        "limsup" => "lim sup",
        "ll" => "≪",
        "llcorner" => "⌞",
        "lmoustache" => "⎰",
        "lnapprox" => "⪉",
        "lneq" => "⪇",
        "lneqq" => "≨",
        "lnot" | "textlnot" => "¬",
        "lnsim" => "⋦",
        "longleftarrow" => "⟵",
        "longleftrightarrow" => "⟷",
        "longmapsto" => "⟼",
        "longrightarrow" => "⟶",
        "looparrowleft" => "↫",
        "looparrowright" => "↬",
        "lozenge" => "◊",
        "lrcorner" => "⌟",
        "ltimes" => "⋉",
        "lvert" | "mid" | "rvert" | "vert" => "|",
        "male" => "♂",
        "mapsto" => "↦",
        "max" => "max",
        "measuredangle" => "∡",
        "mercury" => "☿",
        "mho" | "textmho" => "℧",
        "min" => "min",
        "mp" | "textmp" => "∓",
        "mu" => "μ",
        "multimap" => "⊸",
        "nLeftarrow" => "⇍",
        "nLeftrightarrow" => "⇎",
        "nRightarrow" => "⇏",
        "nVDash" => "⊯",
        "nVdash" => "⊮",
        "nabla" => "∇",
        "natural" => "♮",
        "nearrow" => "↗",
        "neptune" => "♆",
        "neq" => "≠",
        "nexists" => "∄",
        "ng" => "ŋ",
        "ngeq" => "≱",
        "ngtr" => "≯",
        "ni" => "∋",
        "nleftarrow" => "↚",
        "nleftrightarrow" => "↮",
        "nleq" => "≰",
        "nless" => "≮",
        "nmid" => "∤",
        "nolinebreak" => "\u{2060}",
        "notgreaterless" => "≹",
        "notin" => "∉",
        "notlessgreater" => "≸",
        "nparallel" => "∦",
        "nprec" => "⊀",
        "nrightarrow" => "↛",
        "nsubseteq" => "⊈",
        "nsucc" => "⊁",
        "nsupseteq" => "⊉",
        "ntriangleleft" => "⋪",
        "ntrianglelefteq" => "⋬",
        "ntriangleright" => "⋫",
        "ntrianglerighteq" => "⋭",
        "nu" => "ν",
        "nvDash" => "⊭",
        "nvdash" => "⊬",
        "nwarrow" => "↖",
        "o" => "ø",
        "odot" => "⊙",
        "oe" => "œ",
        "oint" => "∮",
        "omega" => "ω",
        "omicron" => "ο",
        "ominus" => "⊖",
        "openbracketleft" => "〚",
        "openbracketright" => "〛",
        "original" => "⊶",
        "oslash" => "⊘",
        "parallel" => "∥",
        "partial" => "∂",
        "perp" => "⊥",
        "perspcorrespond" => "⩞",
        "phi" => "ϕ",
        "pi" => "π",
        "pisces" => "♓",
        "pitchfork" => "⋔",
        "pluto" => "♇",
        "pm" | "textpm" => "±",
        "prec" => "≺",
        "precapprox" => "⪷",
        "preccurlyeq" | "preceq" => "≼",
        "precedesnotsimilar" => "⋨",
        "precnapprox" => "⪹",
        "precneqq" => "⪵",
        "precsim" => "≾",
        "prod" => "∏",
        "propto" => "∝",
        "psi" => "ψ",
        "qquad" => "    ",
        "quad" => "  ",
        "quarternote" => "♩",
        "quotedblbase" => "„",
        "quotesinglbase" => "‚",
        "rangle" => "⟩",
        "rbrace" | "}" => "}",
        "rceil" => "⌉",
        "recorder" => "⌕",
        "rfloor" => "⌋",
        "rho" => "ρ",
        "rightangle" => "∟",
        "rightanglearc" => "⊾",
        "rightarrow" | "textrightarrow" | "to" => "→",
        "rightarrowtail" => "↣",
        "rightharpoondown" => "⇁",
        "rightharpoonup" => "⇀",
        "rightleftarrows" => "⇄",
        "rightleftharpoons" => "⇌",
        "rightmoon" => "☾",
        "rightrightarrows" => "⇉",
        "rightsquigarrow" => "⇝",
        "rightthreetimes" => "⋌",
        "risingdotseq" => "≓",
        "rmoustache" => "⎱",
        "rtimes" => "⋊",
        "sagittarius" => "♐",
        "saturn" => "♄",
        "scorpio" => "♏",
        "searrow" => "↘",
        "setminus" | "smallsetminus" => "∖",
        "sharp" => "♯",
        "sigma" => "σ",
        "sim" => "∼",
        "simeq" => "≃",
        "sinh" => "sinh",
        "smile" => "⌣",
        "sphericalangle" => "∢",
        "sqcap" => "⊓",
        "sqcup" => "⊔",
        "sqrint" => "⨖",
        "sqsubset" => "⊏",
        "sqsubseteq" => "⊑",
        "sqsupset" => "⊐",
        "sqsupseteq" => "⊒",
        "square" => "□",
        "ss" => "ß",
        "star" => "⋆",
        "starequal" => "≛",
        "subset" => "⊂",
        "subseteq" => "⊆",
        "subseteqq" => "⫅",
        "subsetneq" => "⊊",
        "subsetneqq" => "⫋",
        "succ" => "≻",
        "succapprox" => "⪸",
        "succcurlyeq" | "succeq" => "≽",
        "succnapprox" => "⪺",
        "succneqq" => "⪶",
        "succnsim" => "⋩",
        "succsim" => "≿",
        "sum" => "∑",
        "sup" => "sup",
        "supset" => "⊃",
        "supseteq" => "⊇",
        "supseteqq" => "⫆",
        "supsetneq" => "⊋",
        "supsetneqq" => "⫌",
        "surd" => "√",
        "surfintegral" => "∯",
        "swarrow" => "↙",
        "tanh" => "tanh",
        "tau" => "τ",
        "taurus" => "♉",
        "textTheta" => "ϴ",
        "textacutedbl" => "˝",
        "textasciiacute" => "´",
        "textasciibreve" => "˘",
        "textasciicaron" => "ˇ",
        "textasciicircum" => "ˆ",
        "textasciidieresis" => "¨",
        "textasciigrave" => "`",
        "textasciimacron" => "¯",
        "textasciitilde" => "~",
        "textasteriskcentered" => "⁎",
        "textbaht" => "฿",
        "textblank" => "␢",
        "textbrokenbar" => "¦",
        "textbullet" => "•",
        "textcelsius" => "℃",
        "textcent" => "¢",
        "textcircledP" => "℗",
        "textcolonmonetary" => "₡",
        "textcompwordmark" => "‌",
        "textcopyright" => "©",
        "textcurrency" => "¤",
        "textdaggerdbl" => "‡",
        "textdegree" => "°",
        "textdiscount" => "⁒",
        "textdong" => "₫",
        "textdoublepipe" => "ǂ",
        "textemdash" => "—",
        "textendash" => "–",
        "textestimated" => "℮",
        "texteuro" => "€",
        "textexclamdown" => "¡",
        "textflorin" => "ƒ",
        "textfractionsolidus" => "⁄",
        "textglotstop" => "ʔ",
        "texthvlig" => "ƕ",
        "textinterrobang" => "‽",
        "textlangle" => "〈",
        "textlira" => "₤",
        "textmu" => "µ",
        "textnaira" => "₦",
        "textnrleg" => "ƞ",
        "textnumero" => "№",
        "textohm" => "Ω",
        "textonehalf" => "½",
        "textonequarter" => "¼",
        "textonesuperior" => "¹",
        "textopenbullet" => "◦",
        "textordfeminine" => "ª",
        "textordmasculine" => "º",
        "textparagraph" => "¶",
        "textperiodcentered" => "˙",
        "textpertenthousand" => "‱",
        "textperthousand" => "‰",
        "textpeso" => "₱",
        "textphi" => "ɸ",
        "textquestiondown" => "¿",
        "textquotedblleft" => "“",
        "textquotedblright" => "”",
        "textquoteleft" => "‘",
        "textquoteright" => "’",
        "textquotesingle" => "'",
        "textrangle" => "〉",
        "textrecipe" => "℞",
        "textreferencemark" => "※",
        "textregistered" => "®",
        "textschwa" => "ə",
        "textsection" => "§",
        "textservicemark" => "℠",
        "textsterling" => "£",
        "texttheta" | "theta" => "θ",
        "textthreequarters" => "¾",
        "textthreesuperior" => "³",
        "texttildelow" => "˜",
        "texttimes" | "times" => "×",
        "texttrademark" => "™",
        "textturnk" => "ʞ",
        "texttwosuperior" => "²",
        "textuparrow" | "uparrow" => "↑",
        "textvartheta" | "vartheta" => "ϑ",
        "textvisiblespace" => "␣",
        "textwon" => "₩",
        "textyen" => "¥",
        "th" => "þ",
        "therefore" => "∴",
        "tildetrpl" => "≋",
        "top" => "⊤",
        "triangledown" => "▿",
        "triangleleft" => "◃",
        "trianglelefteq" => "⊴",
        "triangleq" => "≜",
        "triangleright" => "▹",
        "trianglerighteq" => "⊵",
        "truestate" => "⊧",
        "twoheadleftarrow" => "↞",
        "twoheadrightarrow" => "↠",
        "ulcorner" => "⌜",
        "updownarrow" => "↕",
        "upharpoonleft" => "↿",
        "upharpoonright" => "↾",
        "uplus" => "⊎",
        "upsilon" => "υ",
        "upuparrows" => "⇈",
        "uranus" => "♅",
        "urcorner" => "⌝",
        "varepsilon" => "ε",
        "varkappa" => "ϰ",
        "varperspcorrespond" => "⌆",
        "varphi" => "φ",
        "varpi" => "ϖ",
        "varrho" => "ϱ",
        "varsigma" => "ς",
        "vartriangle" => "▵",
        "vartriangleleft" => "⊲",
        "vartriangleright" => "⊳",
        "vdash" => "⊢",
        "vdots" => "⋮",
        "vee" => "∨",
        "veebar" => "⊻",
        "venus" => "♀",
        "verymuchgreater" => "⋙",
        "verymuchless" => "⋘",
        "virgo" => "♍",
        "volintegral" => "∰",
        "wedge" => "∧",
        "wp" => "℘",
        "wr" => "≀",
        "xi" => "ξ",
        "zeta" => "ζ",
        _ => return None,
    })
}

fn styled(name: &str, value: &str) -> String {
    let (upper, lower, exceptions, glyphs) = match name {
        "mathbf" => (0x1d400, 0x1d41a, "", ""),
        "mathsf" => (0x1d5a0, 0x1d5ba, "", ""),
        "mathtt" => (0x1d670, 0x1d68a, "", ""),
        "mathbb" => (0x1d538, 0x1d552, "CHNPQRZ", "ℂℍℕℙℚℝℤ"),
        "mathit" => (0x1d434, 0x1d44e, "h", "ℎ"),
        "mathcal" | "mathscr" => (0x1d49c, 0x1d4b6, "BEFHILMRego", "ℬℰℱℋℐℒℳℛℯℊℴ"),
        "mathfrak" => (0x1d504, 0x1d51e, "CHIRZ", "ℭℌℑℜℨ"),
        _ => return value.into(),
    };
    value
        .chars()
        .map(|ch| {
            if let Some(i) = exceptions.chars().position(|c| c == ch) {
                return glyphs.chars().nth(i).unwrap_or(ch);
            }
            let offset = if ch.is_ascii_uppercase() {
                upper + u32::from(ch) - u32::from('A')
            } else if ch.is_ascii_lowercase() {
                lower + u32::from(ch) - u32::from('a')
            } else {
                return ch;
            };
            char::from_u32(offset).unwrap_or(ch)
        })
        .collect()
}

/// Preserve the original expression if the complete notation cannot be represented.
pub fn convert_latex_fragment(fragment: &str) -> String {
    Math::new(fragment)
        .read(true, None)
        .map(|value| value.trim_matches('\n').to_owned())
        .unwrap_or_else(|| fragment.into())
}
