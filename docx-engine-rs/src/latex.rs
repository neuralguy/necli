use crate::xml::{escape_attr, escape_text};
use serde_json::Value;
use std::sync::OnceLock;

fn symbols() -> &'static Value {
    static DATA: OnceLock<Value> = OnceLock::new();
    DATA.get_or_init(|| {
        serde_json::from_str(include_str!("math_data.json")).expect("valid compiled math data")
    })
}
fn lookup(section: &str, name: &str) -> Option<&'static str> {
    symbols()[section][name].as_str()
}
fn contains(section: &str, name: &str) -> bool {
    symbols()[section]
        .as_array()
        .is_some_and(|values| values.iter().any(|value| value.as_str() == Some(name)))
}
fn math_run(text: &str, plain: bool) -> String {
    if text.is_empty() {
        return String::new();
    }
    let props = if plain {
        "<m:rPr><m:sty m:val=\"p\"/></m:rPr>"
    } else {
        ""
    };
    format!(
        "<m:r>{props}<m:t xml:space=\"preserve\">{}</m:t></m:r>",
        escape_text(text)
    )
}
fn wrap_style(xml: String, style: &str) -> String {
    xml.replacen(
        "<m:r>",
        &format!("<m:r><m:rPr><m:sty m:val=\"{style}\"/></m:rPr>"),
        1,
    )
}
struct Parser {
    source: Vec<char>,
    pos: usize,
}
impl Parser {
    fn new(text: &str) -> Self {
        Self {
            source: text.chars().collect(),
            pos: 0,
        }
    }
    fn peek(&self) -> Option<char> {
        self.source.get(self.pos).copied()
    }
    fn eat(&mut self) -> Option<char> {
        let value = self.peek()?;
        self.pos += 1;
        Some(value)
    }
    fn skip(&mut self) {
        while self.peek().is_some_and(char::is_whitespace) {
            self.pos += 1;
        }
    }
    fn starts(&self, s: &str) -> bool {
        self.source[self.pos..]
            .iter()
            .copied()
            .take(s.chars().count())
            .eq(s.chars())
    }
    fn read_name(&mut self) -> String {
        let mut name = String::new();
        while self.peek().is_some_and(|c| c.is_ascii_alphabetic()) {
            name.push(self.eat().unwrap());
        }
        if name.is_empty() {
            if let Some(ch) = self.eat() {
                name.push(ch)
            }
        }
        name
    }
    fn braces(&mut self) -> Result<String, String> {
        self.skip();
        if self.eat() != Some('{') {
            return Err("Expected { here".into());
        }
        let mut level = 1;
        let mut out = String::new();
        while let Some(ch) = self.eat() {
            if ch == '{' {
                level += 1
            }
            if ch == '}' {
                level -= 1;
                if level == 0 {
                    return Ok(out);
                }
            }
            out.push(ch);
        }
        Err("Missing matching }".into())
    }
    fn group(&mut self) -> Result<String, String> {
        self.skip();
        match self.peek() {
            Some('{') => {
                self.eat();
                let out = self.seq(|p| p.peek() == Some('}'))?;
                if self.eat() != Some('}') {
                    return Err("Missing matching }".into());
                }
                Ok(out)
            }
            Some('\\') => {
                self.eat();
                self.control()
            }
            Some(ch) if !"{}^_&".contains(ch) => {
                self.eat();
                Ok(math_run(&ch.to_string(), false))
            }
            _ => Err("An argument is required here".into()),
        }
    }
    fn seq<F: Fn(&Self) -> bool>(&mut self, stop: F) -> Result<String, String> {
        let mut atoms: Vec<String> = Vec::new();
        loop {
            self.skip();
            if self.peek().is_none() || stop(self) {
                break;
            }
            let ch = self.peek().unwrap();
            if ch == '^' || ch == '_' {
                self.eat();
                let script = self.group()?;
                let base = atoms.pop().unwrap_or_default();
                let other = self.peek();
                if other.is_some_and(|value| (value == '^' || value == '_') && value != ch) {
                    self.eat();
                    let second = self.group()?;
                    let (sub, sup) = if ch == '_' {
                        (script, second)
                    } else {
                        (second, script)
                    };
                    atoms.push(format!("<m:sSubSup><m:e>{base}</m:e><m:sub>{sub}</m:sub><m:sup>{sup}</m:sup></m:sSubSup>"));
                } else if ch == '^' {
                    atoms.push(format!(
                        "<m:sSup><m:e>{base}</m:e><m:sup>{script}</m:sup></m:sSup>"
                    ))
                } else {
                    atoms.push(format!(
                        "<m:sSub><m:e>{base}</m:e><m:sub>{script}</m:sub></m:sSub>"
                    ))
                }
                continue;
            }
            atoms.push(self.atom()?);
        }
        Ok(atoms.concat())
    }
    fn atom(&mut self) -> Result<String, String> {
        self.skip();
        match self.peek() {
            Some('{') => self.group(),
            Some('}') => Err("Unexpected }".into()),
            Some('\\') => {
                self.eat();
                self.control()
            }
            Some(ch) => {
                let mut text = String::new();
                while let Some(ch) = self.peek() {
                    if "\\{}^_&\n".contains(ch) {
                        break;
                    }
                    text.push(ch);
                    self.eat();
                }
                if text.is_empty() {
                    return Err(format!("Cannot parse: \"{ch}\""));
                }
                // The original bridge splits a trailing multi-character atom
                // before a script, and also at end-of-input.
                if (matches!(self.peek(), Some('^' | '_')) || self.peek().is_none())
                    && text.chars().count() > 1
                {
                    text.pop();
                    self.pos -= 1;
                }
                Ok(math_run(&text, false))
            }
            None => Ok(String::new()),
        }
    }
    fn delimiter(&mut self) -> Result<String, String> {
        self.skip();
        if self.peek() == Some('\\') {
            self.eat();
            let name = self.read_name();
            return lookup("LEFT_RIGHT_CHARS", &name)
                .map(ToOwned::to_owned)
                .ok_or(format!("Unsupported delimiter: \\{name}"));
        }
        let ch = self.eat().ok_or("missing delimiter")?;
        lookup("LEFT_RIGHT_CHARS", &ch.to_string())
            .map(ToOwned::to_owned)
            .ok_or(format!("Unsupported delimiter: \"{ch}\""))
    }
    fn accent(&mut self, character: &str) -> Result<String, String> {
        let base = self.group()?;
        Ok(format!(
            "<m:acc><m:accPr><m:chr m:val=\"{}\"/></m:accPr><m:e>{base}</m:e></m:acc>",
            escape_attr(character)
        ))
    }
    fn nary(&mut self, symbol: &str, lim: &str) -> Result<String, String> {
        let mut sub = String::new();
        let mut sup = String::new();
        for _ in 0..2 {
            self.skip();
            match self.peek() {
                Some('_') if sub.is_empty() => {
                    self.eat();
                    sub = self.group()?
                }
                Some('^') if sup.is_empty() => {
                    self.eat();
                    sup = self.group()?
                }
                _ => break,
            }
        }
        self.skip();
        let operand = if self.peek() == Some('{') {
            self.group()?
        } else {
            String::new()
        };
        let hide_sub = if sub.is_empty() {
            "<m:subHide m:val=\"1\"/>"
        } else {
            ""
        };
        let hide_sup = if sup.is_empty() {
            "<m:supHide m:val=\"1\"/>"
        } else {
            ""
        };
        let sub_xml = if sub.is_empty() {
            String::new()
        } else {
            format!("<m:sub>{sub}</m:sub>")
        };
        let sup_xml = if sup.is_empty() {
            String::new()
        } else {
            format!("<m:sup>{sup}</m:sup>")
        };
        Ok(format!("<m:nary><m:naryPr><m:chr m:val=\"{}\"/><m:limLoc m:val=\"{lim}\"/>{hide_sub}{hide_sup}</m:naryPr>{sub_xml}{sup_xml}<m:e>{operand}</m:e></m:nary>",escape_attr(symbol)))
    }
    fn matrix(&mut self, env: &str) -> Result<String, String> {
        if env == "array" {
            self.braces()?;
        }
        let mut rows: Vec<Vec<String>> = vec![Vec::new()];
        loop {
            let value =
                self.seq(|p| p.peek() == Some('&') || p.starts("\\\\") || p.starts("\\end"))?;
            rows.last_mut().unwrap().push(value);
            if self.peek() == Some('&') {
                self.eat();
                continue;
            }
            if self.starts("\\\\") {
                self.pos += 2;
                rows.push(Vec::new());
                continue;
            }
            if self.starts("\\end") {
                self.pos += 4;
                let closing = self.braces()?;
                if closing != env {
                    return Err(format!(
                        "\\end{{{closing}}} does not match \\begin{{{env}}}"
                    ));
                }
                break;
            }
            return Err(format!("\\begin{{{env}}} is missing \\end{{{env}}}"));
        }
        let mut body = String::new();
        for row in rows {
            if row.len() == 1 && row[0].is_empty() {
                continue;
            }
            body.push_str("<m:mr>");
            for col in row {
                body.push_str(&format!("<m:e>{col}</m:e>"))
            }
            body.push_str("</m:mr>");
        }
        let matrix = format!("<m:m>{body}</m:m>");
        let Some(pair) = symbols()["MATRIX_DELIMS"][env].as_array() else {
            return Ok(matrix);
        };
        let beg = pair[0].as_str().unwrap_or("");
        let end = pair[1].as_str().unwrap_or("");
        Ok(format!("<m:d><m:dPr><m:begChr m:val=\"{}\"/><m:endChr m:val=\"{}\"/></m:dPr><m:e>{matrix}</m:e></m:d>",escape_attr(beg),escape_attr(end)))
    }
    fn control(&mut self) -> Result<String, String> {
        let name = self.read_name();
        if let Some(s) = lookup("LATEX_SYMBOLS", &name) {
            return Ok(math_run(s, false));
        }
        if let Some(pair) = symbols()["NARY_OPS"][&name].as_array() {
            let symbol = pair[0].as_str().unwrap_or("");
            let location = pair[1].as_str().unwrap_or("");
            return self.nary(symbol, location);
        }
        if let Some(accent) = lookup("ACCENT_CHARS", &name) {
            return self.accent(accent);
        }
        if contains("LATEX_FUNCTIONS", &name) {
            return Ok(math_run(&name, true));
        }
        match name.as_str() {
            "frac" | "dfrac" | "tfrac" => {
                let num = self.group()?;
                let den = self.group()?;
                Ok(format!(
                    "<m:f><m:num>{num}</m:num><m:den>{den}</m:den></m:f>"
                ))
            }
            "binom" => {
                let num = self.group()?;
                let den = self.group()?;
                Ok(format!("<m:d><m:e><m:f><m:fPr><m:type m:val=\"noBar\"/></m:fPr><m:num>{num}</m:num><m:den>{den}</m:den></m:f></m:e></m:d>"))
            }
            "sqrt" => {
                self.skip();
                let mut degree = String::new();
                if self.peek() == Some('[') {
                    self.eat();
                    let start = self.pos;
                    while self.peek().is_some_and(|c| c != ']') {
                        self.eat();
                    }
                    if self.peek() != Some(']') {
                        return Err("Missing matching ]".into());
                    }
                    let fragment = self.source[start..self.pos].iter().collect::<String>();
                    let mut nested = Parser::new(&fragment);
                    degree = nested.seq(|p| p.peek().is_none())?;
                    self.eat();
                }
                let inner = self.group()?;
                if degree.is_empty() {
                    Ok(format!("<m:rad><m:radPr><m:degHide m:val=\"1\"/></m:radPr><m:deg/><m:e>{inner}</m:e></m:rad>"))
                } else {
                    Ok(format!(
                        "<m:rad><m:deg>{degree}</m:deg><m:e>{inner}</m:e></m:rad>"
                    ))
                }
            }
            "overline" | "underline" => {
                let pos = if name == "overline" { "top" } else { "bot" };
                let inner = self.group()?;
                Ok(format!(
                    "<m:bar><m:barPr><m:pos m:val=\"{pos}\"/></m:barPr><m:e>{inner}</m:e></m:bar>"
                ))
            }
            "underbrace" | "overbrace" => {
                let (character, pos) = if name == "underbrace" {
                    ("⏟", "bot")
                } else {
                    ("⏞", "top")
                };
                let inner = self.group()?;
                Ok(format!("<m:groupChr><m:groupChrPr><m:chr m:val=\"{character}\"/><m:pos m:val=\"{pos}\"/></m:groupChrPr><m:e>{inner}</m:e></m:groupChr>"))
            }
            "overset" | "stackrel" | "underset" => {
                let annotation = self.group()?;
                let base = self.group()?;
                let tag = if name == "underset" {
                    "limLow"
                } else {
                    "limUpp"
                };
                Ok(format!(
                    "<m:{tag}><m:e>{base}</m:e><m:lim>{annotation}</m:lim></m:{tag}>"
                ))
            }
            "mathbf" | "boldsymbol" | "mathit" => {
                let inner = self.group()?;
                Ok(wrap_style(inner, if name == "mathit" { "i" } else { "b" }))
            }
            "mathnormal" => self.group(),
            "mathbb" | "mathcal" | "mathfrak" | "mathsf" | "mathtt" => {
                let plain = self.braces()?;
                let mut result = String::new();
                for ch in plain.chars() {
                    if ch.is_whitespace() {
                        result.push(ch);
                        continue;
                    }
                    let mapping = symbols()["STYLED_CHARS"][&name][ch.to_string()].as_str();
                    result.push_str(mapping.ok_or(format!("\\{name} does not support {ch}"))?);
                }
                Ok(math_run(&result, false))
            }
            "text" | "mathrm" | "operatorname" => Ok(math_run(&self.braces()?, true)),
            "lim" | "liminf" | "limsup" | "argmax" | "argmin" => {
                self.skip();
                if self.peek() == Some('_') {
                    self.eat();
                    let lower = self.group()?;
                    Ok(format!(
                        "<m:limLow><m:e>{}</m:e><m:lim>{lower}</m:lim></m:limLow>",
                        math_run(&name, true)
                    ))
                } else {
                    Ok(math_run(&name, true))
                }
            }
            "left" => {
                let beg = self.delimiter()?;
                let body = self.seq(|p| p.starts("\\right"))?;
                if !self.starts("\\right") {
                    return Err("\\left is missing a matching \\right".into());
                }
                self.pos += 6;
                let end = self.delimiter()?;
                Ok(format!("<m:d><m:dPr><m:begChr m:val=\"{}\"/><m:endChr m:val=\"{}\"/></m:dPr><m:e>{body}</m:e></m:d>",escape_attr(&beg),escape_attr(&end)))
            }
            "begin" => {
                let env = self.braces()?;
                if !symbols()["MATRIX_DELIMS"]
                    .as_object()
                    .unwrap()
                    .contains_key(&env)
                {
                    return Err(format!("Unsupported environment: \\begin{{{env}}}"));
                }
                self.matrix(&env)
            }
            "substack" => {
                let src = self.braces()?;
                let mut nested = Parser::new(&src);
                let mut body = String::new();
                while nested.pos < nested.source.len() {
                    let row = nested.seq(|p| p.starts("\\\\"))?;
                    body.push_str(&format!("<m:mr><m:e>{row}</m:e></m:mr>"));
                    if nested.starts("\\\\") {
                        nested.pos += 2
                    } else {
                        break;
                    }
                }
                Ok(format!("<m:m>{body}</m:m>"))
            }
            "not" => {
                let inner = self.group()?;
                let candidates = [
                    ("=", "≠"),
                    ("∈", "∉"),
                    ("⊂", "⊄"),
                    ("⊃", "⊅"),
                    ("⊆", "⊈"),
                    ("⊇", "⊉"),
                    ("≤", "≰"),
                    ("≥", "≱"),
                    ("≈", "≉"),
                    ("≡", "≢"),
                    ("∼", "≁"),
                ];
                for (source, target) in candidates {
                    if inner == math_run(source, false) {
                        return Ok(math_run(target, false));
                    }
                }
                Ok(format!(
                    "<m:acc><m:accPr><m:chr m:val=\"̸\"/></m:accPr><m:e>{inner}</m:e></m:acc>"
                ))
            }
            "," | ";" | ":" | " " | "!" | "quad" | "qquad" | "enspace" | "thinspace"
            | "medspace" | "thickspace" => Ok(math_run(" ", false)),
            "displaystyle" | "textstyle" | "scriptstyle" | "scriptscriptstyle" => Ok(String::new()),
            "\\" => Err("\\\\ is only allowed inside matrix environments".into()),
            "{" | "}" | "%" | "&" | "$" | "#" | "_" | "^" => Ok(math_run(&name, false)),
            _ => Err(format!("Unsupported command: \\{name}")),
        }
    }
}
pub fn latex_to_omml(input: &str) -> Result<String, String> {
    let mut parser = Parser::new(input);
    let out = parser.seq(|p| p.peek().is_none())?;
    if parser.pos < parser.source.len() {
        return Err("Unparsed LaTeX input".into());
    }
    Ok(out)
}
