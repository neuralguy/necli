//! Bidirectional handling of editable Office Math markup.
use super::xml_utils::{
    escape_xml_attr as attr, escape_xml_text as esc, root, unescape_xml_text, XNode,
};
use regex::Regex;
use serde_json::Value;
use std::sync::LazyLock;
pub type LatexError = String;
pub static LATEX_SYMBOLS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"alpha":"α","beta":"β","gamma":"γ","delta":"δ","epsilon":"ε","varepsilon":"ε","zeta":"ζ","eta":"η","theta":"θ","vartheta":"ϑ","iota":"ι","kappa":"κ","lambda":"λ","mu":"μ","nu":"ν","xi":"ξ","pi":"π","rho":"ρ","sigma":"σ","tau":"τ","upsilon":"υ","phi":"φ","varphi":"ϕ","chi":"χ","psi":"ψ","omega":"ω","Gamma":"Γ","Delta":"Δ","Theta":"Θ","Lambda":"Λ","Xi":"Ξ","Pi":"Π","Sigma":"Σ","Upsilon":"Υ","Phi":"Φ","Psi":"Ψ","Omega":"Ω","infty":"∞","pm":"±","mp":"∓","times":"×","div":"÷","cdot":"⋅","ast":"*","le":"≤","leq":"≤","ge":"≥","geq":"≥","ne":"≠","neq":"≠","approx":"≈","equiv":"≡","sim":"∼","propto":"∝","to":"→","rightarrow":"→","leftarrow":"←","leftrightarrow":"↔","rightleftharpoons":"⇌","Rightarrow":"⇒","Leftarrow":"⇐","Leftrightarrow":"⇔","partial":"∂","nabla":"∇","in":"∈","notin":"∉","subset":"⊂","supset":"⊃","subseteq":"⊆","supseteq":"⊇","cup":"∪","cap":"∩","forall":"∀","exists":"∃","wedge":"∧","vee":"∨","neg":"¬","angle":"∠","perp":"⊥","mid":"∣","vert":"|","parallel":"∥","ldots":"…","cdots":"⋯","vdots":"⋮","ddots":"⋱","prime":"′","circ":"∘","degree":"°","bullet":"∙","star":"⋆","emptyset":"∅","hbar":"ℏ","ell":"ℓ","Re":"ℜ","Im":"ℑ","aleph":"ℵ","therefore":"∴","because":"∵","iff":"⇔","implies":"⇒","impliedby":"⇐","mapsto":"↦","longmapsto":"⟼","setminus":"∖","backslash":"\\","triangle":"△","triangledown":"▽","triangleleft":"◁","triangleright":"▷","oplus":"⊕","ominus":"⊖","otimes":"⊗","oslash":"⊘","odot":"⊙","bigcirc":"○","diamond":"⋄","square":"□","clubsuit":"♣","diamondsuit":"♢","heartsuit":"♡","spadesuit":"♠","land":"∧","lor":"∨","lnot":"¬","top":"⊤","bot":"⊥","uparrow":"↑","downarrow":"↓","updownarrow":"↕","Uparrow":"⇑","Downarrow":"⇓","Updownarrow":"⇕","vdash":"⊢","nvdash":"⊬","models":"⊨","nmodels":"⊭","varnothing":"∅","longleftrightarrow":"⟷"}"###).expect("math symbol table")
});
pub static MATHBB_UPPERCASE: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"A":"𝔸","B":"𝔹","C":"ℂ","D":"𝔻","E":"𝔼","F":"𝔽","G":"𝔾","H":"ℍ","I":"𝕀","J":"𝕁","K":"𝕂","L":"𝕃","M":"𝕄","N":"ℕ","O":"𝕆","P":"ℙ","Q":"ℚ","R":"ℝ","S":"𝕊","T":"𝕋","U":"𝕌","V":"𝕍","W":"𝕎","X":"𝕏","Y":"𝕐","Z":"ℤ"}"###).expect("math symbol table")
});
pub static MATH_STYLE_OFFSETS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"mathbf":[119808,119834,120782],"mathit":[119860,119886,null],"mathsf":[120224,120250,120802],"mathtt":[120432,120458,120822]}"###).expect("math symbol table")
});
pub static MATH_STYLE_SPECIALS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"mathcal":{"B":"ℬ","E":"ℰ","F":"ℱ","H":"ℋ","I":"ℐ","L":"ℒ","M":"ℳ","R":"ℛ","e":"ℯ","g":"ℊ","o":"ℴ","A":"𝒜","C":"𝒞","D":"𝒟","G":"𝒢","J":"𝒥","K":"𝒦","N":"𝒩","O":"𝒪","P":"𝒫","Q":"𝒬","S":"𝒮","T":"𝒯","U":"𝒰","V":"𝒱","W":"𝒲","X":"𝒳","Y":"𝒴","Z":"𝒵","a":"𝒶","b":"𝒷","c":"𝒸","d":"𝒹","f":"𝒻","h":"𝒽","i":"𝒾","j":"𝒿","k":"𝓀","l":"𝓁","m":"𝓂","n":"𝓃","p":"𝓅","q":"𝓆","r":"𝓇","s":"𝓈","t":"𝓉","u":"𝓊","v":"𝓋","w":"𝓌","x":"𝓍","y":"𝓎","z":"𝓏"},"mathfrak":{"C":"ℭ","H":"ℌ","I":"ℑ","R":"ℜ","Z":"ℨ","A":"𝔄","B":"𝔅","D":"𝔇","E":"𝔈","F":"𝔉","G":"𝔊","J":"𝔍","K":"𝔎","L":"𝔏","M":"𝔐","N":"𝔑","O":"𝔒","P":"𝔓","Q":"𝔔","S":"𝔖","T":"𝔗","U":"𝔘","V":"𝔙","W":"𝔚","X":"𝔛","Y":"𝔜","a":"𝔞","b":"𝔟","c":"𝔠","d":"𝔡","e":"𝔢","f":"𝔣","g":"𝔤","h":"𝔥","i":"𝔦","j":"𝔧","k":"𝔨","l":"𝔩","m":"𝔪","n":"𝔫","o":"𝔬","p":"𝔭","q":"𝔮","r":"𝔯","s":"𝔰","t":"𝔱","u":"𝔲","v":"𝔳","w":"𝔴","x":"𝔵","y":"𝔶","z":"𝔷"}}"###).expect("math symbol table")
});
pub static LATEX_FUNCTIONS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"["arccos","arcsin","arctan","arg","cos","cosh","cot","coth","csc","deg","det","dim","exp","gcd","inf","ker","ln","log","max","min","mod","sec","sin","sinh","sup","tan","tanh"]"###).expect("math symbol table")
});
pub static NARY_OPS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"sum":["∑","undOvr"],"prod":["∏","undOvr"],"coprod":["∐","undOvr"],"bigcup":["⋃","undOvr"],"bigcap":["⋂","undOvr"],"int":["∫","subSup"],"iint":["∬","subSup"],"iiint":["∭","subSup"],"oint":["∮","subSup"],"iiiint":["⨌","subSup"],"idotsint":["∫⋯∫","subSup"],"bigsqcup":["⨆","undOvr"],"bigvee":["⋁","undOvr"],"bigwedge":["⋀","undOvr"],"bigodot":["⨀","undOvr"],"bigotimes":["⨂","undOvr"],"bigoplus":["⨁","undOvr"]}"###).expect("math symbol table")
});
pub static ACCENT_CHARS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"hat":"̂","widehat":"̂","bar":"̄","vec":"⃗","overrightarrow":"⃗","overleftarrow":"⃖","dot":"̇","ddot":"̈","tilde":"̃","widetilde":"̃","check":"̌","breve":"̆"}"###).expect("math symbol table")
});
pub static MATRIX_DELIMS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"matrix":null,"pmatrix":["(",")"],"bmatrix":["[","]"],"Bmatrix":["{","}"],"vmatrix":["|","|"],"Vmatrix":["‖","‖"],"cases":["{",""],"array":null,"aligned":null,"align":null,"align*":null,"gather":null,"gather*":null,"gathered":null,"split":null,"smallmatrix":null}"###).expect("math symbol table")
});
pub static LEFT_RIGHT_CHARS: LazyLock<Value> = LazyLock::new(|| {
    serde_json::from_str(r###"{"(":"(",")":")","[":"[","]":"]","|":"|","vert":"|","lvert":"|","rvert":"|","||":"‖","<":"⟨",">":"⟩","lbrace":"{","rbrace":"}","lgroup":"⟮","rgroup":"⟯",".":"","{":"{","}":"}","Vert":"‖","lVert":"‖","rVert":"‖","langle":"⟨","rangle":"⟩","lfloor":"⌊","rfloor":"⌋","lceil":"⌈","rceil":"⌉"}"###).expect("math symbol table")
});
static OMML_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?s)<m:oMath(?:\s[^>]*)?>.*?</m:oMath>").unwrap());
static MT_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?s)<m:t(?:\s[^>]*)?>(.*?)</m:t>").unwrap());
const OPERATOR_CHARS: &str = "+-−=<>±∓×÷·⋅∙*/!%&|,;:()[]{}∣′″∞→←↔⇒⇐⇔∈∉⊂⊃∪∩∀∃∧∨¬≤≥≠≈≡∼∝⊥∥°∂∇";
pub fn omml_fragments_of(s: &str) -> Vec<&str> {
    OMML_RE.find_iter(s).map(|m| m.as_str()).collect()
}
pub fn math_tokens_of(s: &str) -> Vec<String> {
    MT_RE
        .captures_iter(s)
        .map(|m| unescape_xml_text(&m[1]))
        .collect()
}
fn prop<'a>(n: &'a XNode, tag: &str, key: &str) -> Option<&'a str> {
    n.child(tag)?.child(key)?.attr("m:val")
}
fn on(n: &XNode, tag: &str, key: &str) -> bool {
    prop(n, tag, key).is_some_and(|s| !matches!(s.to_lowercase().as_str(), "0" | "false" | "off"))
}
fn mo(ch: &str, stretch: Option<bool>) -> Result<String, String> {
    let a = stretch
        .map(|v| format!(r#" stretchy="{v}""#))
        .unwrap_or_default();
    Ok(format!("<mo{a}>{}</mo>", esc(ch)?))
}
fn run_text(text: &str, plain: bool) -> Result<String, String> {
    if text.is_empty() {
        return Ok(String::new());
    }
    if plain {
        return Ok(format!("<mi>{}</mi>", esc(text)?));
    }
    let mut chars = text.chars().peekable();
    let mut out = String::new();
    while let Some(c) = chars.next() {
        if c == '.' || c.is_ascii_digit() {
            let mut n = c.to_string();
            while let Some(d) = chars.next_if(|s| *s == '.' || s.is_ascii_digit()) {
                n.push(d)
            }
            out += &format!("<mn>{n}</mn>");
        } else if c.is_ascii_alphabetic() || ('\u{370}'..='\u{3ff}').contains(&c) {
            out += &format!("<mi>{c}</mi>")
        } else if c == ' ' {
            continue;
        } else if OPERATOR_CHARS.contains(c) {
            out += &mo(&c.to_string(), "()[]{}|".contains(c).then_some(false))?
        } else {
            out += &format!("<mtext>{}</mtext>", esc(&c.to_string())?)
        }
    }
    Ok(out)
}
fn children(n: &XNode) -> Result<String, String> {
    n.tags()
        .filter(|n| !n.name.ends_with("Pr"))
        .map(mml)
        .collect()
}
fn slot(n: &XNode, tag: &str) -> Result<String, String> {
    Ok(format!(
        "<mrow>{}</mrow>",
        n.child(tag).map(children).transpose()?.unwrap_or_default()
    ))
}
fn mml(n: &XNode) -> Result<String, String> {
    let body = || slot(n, "m:e");
    let sub = || slot(n, "m:sub");
    let sup = || slot(n, "m:sup");
    Ok(match n.name.as_str() {
        "m:r" => {
            if let Some(spacing) = n
                .path("w:rPr/w:spacing")
                .and_then(|v| v.num("w:val"))
                .filter(|_| n.text() == "\u{200b}")
            {
                let v = spacing as f64 / 240.;
                let decimals = if v == 0. {
                    0
                } else {
                    (5. - v.abs().log10().floor()).clamp(0., 20.) as usize
                };
                let mut s = format!("{v:.decimals$}");
                if s.contains('.') {
                    s = s.trim_end_matches('0').trim_end_matches('.').to_owned()
                }
                return Ok(format!(r#"<mspace width="{s}em"/>"#));
            }
            let plain = prop(n, "m:rPr", "m:sty") == Some("p") || n.path("m:rPr/m:nor").is_some();
            n.named("m:t")
                .map(|t| run_text(&t.text(), plain))
                .collect::<Result<String, _>>()?
        }
        "m:f" => {
            let attrs = match prop(n, "m:fPr", "m:type") {
                Some("noBar") => r#" linethickness="0""#,
                Some("lin" | "skw") => r#" bevelled="true""#,
                _ => "",
            };
            format!(
                "<mfrac{attrs}>{}{}</mfrac>",
                slot(n, "m:num")?,
                slot(n, "m:den")?
            )
        }
        "m:sSup" => format!("<msup>{}{}</msup>", body()?, sup()?),
        "m:sSub" => format!("<msub>{}{}</msub>", body()?, sub()?),
        "m:sSubSup" => format!("<msubsup>{}{}{}</msubsup>", body()?, sub()?, sup()?),
        "m:rad" => {
            if on(n, "m:radPr", "m:degHide") || n.child("m:deg").is_none() {
                format!("<msqrt>{}</msqrt>", body()?)
            } else {
                format!("<mroot>{}{}</mroot>", body()?, slot(n, "m:deg")?)
            }
        }
        "m:d" => {
            let delim = |key: &str, default: &str, stretch: Option<bool>| {
                let s = prop(n, "m:dPr", key).unwrap_or(default);
                if s.is_empty() {
                    Ok(String::new())
                } else {
                    mo(s, stretch)
                }
            };
            let list = n
                .named("m:e")
                .map(|e| Ok::<_, String>(format!("<mrow>{}</mrow>", children(e)?)))
                .collect::<Result<Vec<_>, _>>()?
                .join(&delim("m:sepChr", "|", None)?);
            format!(
                "<mrow>{}{list}{}</mrow>",
                delim("m:begChr", "(", Some(true))?,
                delim("m:endChr", ")", Some(true))?
            )
        }
        "m:nary" => {
            let c = prop(n, "m:naryPr", "m:chr").unwrap_or("∫");
            let under = prop(n, "m:naryPr", "m:limLoc").map_or(c != "∫", |v| v == "undOvr");
            let has_sub = !on(n, "m:naryPr", "m:subHide");
            let has_sup = !on(n, "m:naryPr", "m:supHide");
            let tag = match (has_sub, has_sup, under) {
                (true, true, true) => "munderover",
                (true, true, false) => "msubsup",
                (true, false, true) => "munder",
                (true, false, false) => "msub",
                (false, true, true) => "mover",
                (false, true, false) => "msup",
                _ => "",
            };
            let mut x = mo(c, Some(false))?;
            if has_sub {
                x += &sub()?
            }
            if has_sup {
                x += &sup()?
            }
            if !tag.is_empty() {
                x = format!("<{tag}>{x}</{tag}>")
            }
            format!("<mrow>{x}{}</mrow>", body()?)
        }
        "m:func" => format!(
            "<mrow>{}<mo>\u{2061}</mo>{}</mrow>",
            slot(n, "m:fName")?,
            body()?
        ),
        "m:limLow" | "m:limUpp" => {
            let tag = if n.name == "m:limLow" {
                "munder"
            } else {
                "mover"
            };
            format!("<{tag}>{}{}</{tag}>", body()?, slot(n, "m:lim")?)
        }
        "m:acc" => format!(
            r#"<mover accent="true">{}{}</mover>"#,
            body()?,
            mo(prop(n, "m:accPr", "m:chr").unwrap_or("\u{302}"), None)?
        ),
        "m:bar" | "m:groupChr" => {
            let p = format!("{}Pr", n.name);
            let top = prop(n, &p, "m:pos") == Some("top");
            let tag = if top { "mover" } else { "munder" };
            let glyph = if n.name == "m:groupChr" {
                prop(n, &p, "m:chr").unwrap_or("⏟")
            } else if top {
                "¯"
            } else {
                "_"
            };
            format!("<{tag}>{}{}</{tag}>", body()?, mo(glyph, Some(true))?)
        }
        "m:m" => {
            let mut x = "<mtable>".to_owned();
            for row in n.named("m:mr") {
                x += "<mtr>";
                for cell in row.named("m:e") {
                    x += &format!("<mtd><mrow>{}</mrow></mtd>", children(cell)?)
                }
                x += "</mtr>"
            }
            x + "</mtable>"
        }
        "m:box" | "m:borderBox" | "m:phant" => body()?,
        "m:t" => run_text(&n.text(), false)?,
        _ => children(n)?,
    })
}
pub fn omml_to_mathml(omml: &str) -> Result<String, String> {
    let mut frags = omml_fragments_of(omml);
    if frags.is_empty() {
        frags.push(omml)
    } else {
        let remainder = OMML_RE.replace_all(omml, "");
        if Regex::new(r"<m:oMath[\s/>]|</m:oMath\s*>")
            .unwrap()
            .is_match(&remainder)
        {
            return Err("Malformed OMML fragment".into());
        }
    }
    let mut out = String::new();
    for src in frags {
        let raw = if src.contains("<m:oMath") {
            src.to_owned()
        } else {
            format!("<m:oMath>{src}</m:oMath>")
        };
        let n = root(&raw).map_err(|_| "Malformed OMML fragment")?;
        if n.name != "m:oMath" {
            return Err("Malformed OMML fragment".into());
        }
        let b = children(&n)?;
        if !b.is_empty() {
            out += &format!(
                r#"<math xmlns="http://www.w3.org/1998/Math/MathML" display="block"><mrow>{b}</mrow></math>"#
            )
        }
    }
    Ok(out)
}
pub fn styled_math_text(style: &str, text: &str) -> Result<String, LatexError> {
    let mut out = String::new();
    for c in text.chars() {
        if c.is_whitespace() {
            out.push(c);
            continue;
        }
        if style == "mathbb" && c.is_ascii_uppercase() {
            out += MATHBB_UPPERCASE[c.to_string()]
                .as_str()
                .ok_or("invalid mathbb character")?;
            continue;
        }
        if let Some(s) = MATH_STYLE_SPECIALS[style][c.to_string()].as_str() {
            out += s;
            continue;
        }
        let offsets = if style == "mathbb" {
            [None, Some(0x1d552), Some(0x1d7d8)]
        } else {
            std::array::from_fn(|i| MATH_STYLE_OFFSETS[style][i].as_u64().map(|n| n as u32))
        };
        let code = match c {
            'A'..='Z' => offsets[0].map(|n| n + c as u32 - 65),
            'a'..='z' => offsets[1].map(|n| n + c as u32 - 97),
            '0'..='9' => offsets[2].map(|n| n + c as u32 - 48),
            _ => None,
        };
        out.push(code.and_then(char::from_u32).ok_or_else(|| {
            format!(
                "\\{style} supports only Latin letters{}",
                if offsets[2].is_some() {
                    " and digits"
                } else {
                    ""
                }
            )
        })?)
    }
    Ok(out)
}
fn style(omml: &str, style: &str) -> String {
    static R: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?s)<m:r>(.*?)</m:r>").unwrap());
    static S: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<m:sty\b[^>]*/>").unwrap());
    R.replace_all(omml, |m: &regex::Captures<'_>| {
        let raw = &m[1];
        let (props, content) = raw
            .strip_prefix("<m:rPr>")
            .and_then(|v| v.split_once("</m:rPr>"))
            .unwrap_or(("", raw));
        let props = S.replace_all(props, "");
        format!(r#"<m:r><m:rPr>{props}<m:sty m:val="{style}"/></m:rPr>{content}</m:r>"#)
    })
    .into_owned()
}
fn run(text: &str, plain: bool) -> Result<String, LatexError> {
    if text.is_empty() {
        return Ok(String::new());
    }
    let rp = if plain {
        r#"<m:rPr><m:sty m:val="p"/></m:rPr>"#
    } else {
        ""
    };
    Ok(format!(
        r#"<m:r>{rp}<m:t xml:space="preserve">{}</m:t></m:r>"#,
        esc(text)?
    ))
}
fn accent(base: &str, accent: &str) -> Result<String, LatexError> {
    Ok(format!(
        r#"<m:acc><m:accPr><m:chr m:val="{}"/></m:accPr><m:e>{base}</m:e></m:acc>"#,
        attr(accent)?
    ))
}
fn wrap(body: &str, left: &str, right: &str) -> Result<String, LatexError> {
    Ok(format!(
        r#"<m:d><m:dPr><m:begChr m:val="{}"/><m:endChr m:val="{}"/></m:dPr><m:e>{body}</m:e></m:d>"#,
        attr(left)?,
        attr(right)?
    ))
}
#[derive(Clone, Copy, PartialEq, Eq)]
enum Stop {
    Eof,
    Brace,
    Right,
    Matrix,
    Row,
}
struct Parser<'s> {
    src: &'s str,
    pos: usize,
    depth: usize,
}
impl<'s> Parser<'s> {
    fn new(src: &'s str, depth: usize) -> Self {
        Self { src, pos: 0, depth }
    }
    fn rest(&self) -> &'s str {
        &self.src[self.pos..]
    }
    fn peek(&self) -> Option<char> {
        self.rest().chars().next()
    }
    fn next(&mut self) -> Option<char> {
        let c = self.peek()?;
        self.pos += c.len_utf8();
        Some(c)
    }
    fn skip(&mut self) {
        while self.peek().is_some_and(char::is_whitespace) {
            self.next();
        }
    }
    fn starts(&self, s: &str) -> bool {
        self.rest().starts_with(s)
    }
    fn take(&mut self, s: &str) -> bool {
        if self.starts(s) {
            self.pos += s.len();
            true
        } else {
            false
        }
    }
    fn right(&self) -> bool {
        self.rest()
            .strip_prefix("\\right")
            .is_some_and(|s| !s.starts_with(|c: char| c.is_ascii_alphabetic()))
    }
    fn name(&mut self) -> &'s str {
        let start = self.pos;
        if self.peek().is_some_and(|c| c.is_ascii_alphabetic()) {
            while self.peek().is_some_and(|c| c.is_ascii_alphabetic()) {
                self.next();
            }
        } else {
            self.next();
        }
        &self.src[start..self.pos]
    }
    fn brace_text(&mut self) -> Result<&'s str, LatexError> {
        self.skip();
        if !self.take("{") {
            return Err("Expected { here".into());
        }
        let start = self.pos;
        let mut depth = 1;
        while let Some(c) = self.next() {
            match c {
                '\\' => {
                    self.next();
                }
                '{' => depth += 1,
                '}' => {
                    depth -= 1;
                    if depth == 0 {
                        return Ok(&self.src[start..self.pos - 1]);
                    }
                }
                _ => {}
            }
        }
        Err("Missing matching }".into())
    }
    fn group(&mut self) -> Result<String, LatexError> {
        self.skip();
        if self.take("{") {
            let inner = self.sequence(Stop::Brace)?;
            if !self.take("}") {
                return Err("Missing matching }".into());
            }
            Ok(inner)
        } else if self.take("\\") {
            self.control()
        } else {
            let c = self
                .next()
                .filter(|c| !"{}^_&".contains(*c))
                .ok_or("An argument is required here")?;
            run(&c.to_string(), false)
        }
    }
    fn sequence(&mut self, stop: Stop) -> Result<String, LatexError> {
        if self.depth > 48 {
            return Err("math expression is too deeply nested".into());
        }
        self.depth += 1;
        let mut nodes = Vec::<String>::new();
        loop {
            self.skip();
            let Some(c) = self.peek() else { break };
            if match stop {
                Stop::Eof => false,
                Stop::Brace => c == '}',
                Stop::Right => self.right(),
                Stop::Matrix => c == '&' || self.starts("\\\\") || self.starts("\\end"),
                Stop::Row => self.starts("\\\\"),
            } {
                break;
            }
            if c == '^' || c == '_' {
                self.next();
                let arg = self.group()?;
                let base = nodes.pop().unwrap_or_default();
                if self.peek() == Some(if c == '^' { '_' } else { '^' }) {
                    self.next();
                    let other = self.group()?;
                    let (sub, sup) = if c == '_' { (arg, other) } else { (other, arg) };
                    nodes.push(format!("<m:sSubSup><m:e>{base}</m:e><m:sub>{sub}</m:sub><m:sup>{sup}</m:sup></m:sSubSup>"))
                } else if c == '^' {
                    nodes.push(format!(
                        "<m:sSup><m:e>{base}</m:e><m:sup>{arg}</m:sup></m:sSup>"
                    ))
                } else {
                    nodes.push(format!(
                        "<m:sSub><m:e>{base}</m:e><m:sub>{arg}</m:sub></m:sSub>"
                    ))
                }
            } else {
                nodes.push(self.atom()?)
            }
        }
        self.depth -= 1;
        Ok(nodes.concat())
    }
    fn atom(&mut self) -> Result<String, LatexError> {
        self.skip();
        if self.peek() == Some('{') {
            return self.group();
        }
        if self.peek() == Some('}') {
            return Err("Unexpected }".into());
        }
        if self.take("\\") {
            return self.control();
        }
        let start = self.pos;
        while self.peek().is_some_and(|c| !"\\{}^_&\n".contains(c)) {
            self.next();
        }
        let raw = &self.src[start..self.pos];
        if raw.is_empty() {
            return Err(format!("Cannot parse: \"{}\"", self.peek().unwrap_or(' ')));
        }
        if matches!(self.peek(), Some('^' | '_')) {
            let mut chars = raw.char_indices().rev();
            let (mut i, last) = chars.next().unwrap();
            if last.is_ascii_digit() {
                for (j, c) in chars {
                    if c.is_ascii_digit() || c == '.' {
                        i = j
                    } else {
                        break;
                    }
                }
            }
            if i > 0 {
                self.pos = start + i;
            }
        }
        run(&self.src[start..self.pos], false)
    }
    fn nary(&mut self, c: &str, lim: &str) -> Result<String, LatexError> {
        let mut sub = String::new();
        let mut sup = String::new();
        for _ in 0..2 {
            self.skip();
            if sub.is_empty() && self.take("_") {
                sub = self.group()?
            } else if sup.is_empty() && self.take("^") {
                sup = self.group()?
            } else {
                break;
            }
        }
        self.skip();
        let operand = if self.peek().is_some_and(|c| !"}&_^".contains(c))
            && !self.starts("\\right")
            && !self.starts("\\end")
            && !self.starts("\\\\")
        {
            self.group()?
        } else {
            String::new()
        };
        let mut props = format!(
            r#"<m:naryPr><m:chr m:val="{}"/><m:limLoc m:val="{lim}"/>"#,
            attr(c)?
        );
        let mut args = String::new();
        for (k, v) in [("sub", sub), ("sup", sup)] {
            if v.is_empty() {
                props += &format!(r#"<m:{k}Hide m:val="1"/>"#)
            } else {
                args += &format!("<m:{k}>{v}</m:{k}>")
            }
        }
        Ok(format!(
            "<m:nary>{props}</m:naryPr>{args}<m:e>{operand}</m:e></m:nary>"
        ))
    }
    fn matrix(&mut self, env: &str) -> Result<String, LatexError> {
        let d = MATRIX_DELIMS
            .get(env)
            .ok_or_else(|| format!("Unsupported environment: \\begin{{{env}}}"))?;
        if env == "array" {
            self.brace_text()?;
        }
        let mut matrix = "<m:m>".to_owned();
        let mut row = vec![];
        loop {
            row.push(self.sequence(Stop::Matrix)?);
            if self.take("&") {
                continue;
            }
            if row.len() > 1 || !row[0].is_empty() {
                matrix += "<m:mr>";
                for cell in row.drain(..) {
                    matrix += &format!("<m:e>{cell}</m:e>")
                }
                matrix += "</m:mr>";
            }
            row.clear();
            if self.take("\\\\") {
                continue;
            }
            if !self.take("\\end") {
                return Err(format!("\\begin{{{env}}} is missing \\end{{{env}}}"));
            }
            let end = self.brace_text()?;
            if end != env {
                return Err(format!("\\end{{{end}}} does not match \\begin{{{env}}}"));
            }
            break;
        }
        matrix += "</m:m>";
        if d.is_null() {
            Ok(matrix)
        } else {
            wrap(&matrix, d[0].as_str().unwrap(), d[1].as_str().unwrap())
        }
    }
    fn delim(&mut self) -> Result<&'static str, LatexError> {
        self.skip();
        let escaped = self.take("\\");
        let key = if escaped {
            self.name().to_owned()
        } else {
            self.next().map(|c| c.to_string()).unwrap_or_default()
        };
        LEFT_RIGHT_CHARS[&key].as_str().ok_or_else(|| {
            if escaped {
                format!("Unsupported delimiter: \\{key}")
            } else {
                format!("Unsupported delimiter: \"{key}\"")
            }
        })
    }
    fn control(&mut self) -> Result<String, LatexError> {
        if self.depth > 48 {
            return Err("math expression is too deeply nested".into());
        }
        self.depth += 1;
        let out = self.control_inner();
        self.depth -= 1;
        out
    }
    fn control_inner(&mut self) -> Result<String, LatexError> {
        let name = self.name();
        if let Some(c) = LATEX_SYMBOLS[name].as_str() {
            return run(c, false);
        }
        if let Some(v) = NARY_OPS[name].as_array() {
            return self.nary(v[0].as_str().unwrap(), v[1].as_str().unwrap());
        }
        if let Some(c) = ACCENT_CHARS[name].as_str() {
            return accent(&self.group()?, c);
        }
        if LATEX_FUNCTIONS
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v == name)
        {
            return run(name, true);
        }
        Ok(match name {
            "overset" | "stackrel" | "underset" => {
                let annotation = self.group()?;
                let base = self.group()?;
                let tag = if name == "underset" {
                    "limLow"
                } else {
                    "limUpp"
                };
                format!("<m:{tag}><m:e>{base}</m:e><m:lim>{annotation}</m:lim></m:{tag}>")
            }
            "not" => {
                let base = self.group()?;
                for (a, b) in [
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
                ] {
                    if base == run(a, false)? {
                        return run(b, false);
                    }
                }
                accent(&base, "\u{338}")?
            }
            "frac" | "dfrac" | "tfrac" => format!(
                "<m:f><m:num>{}</m:num><m:den>{}</m:den></m:f>",
                self.group()?,
                self.group()?
            ),
            "binom" => format!(
                r#"<m:d><m:e><m:f><m:fPr><m:type m:val="noBar"/></m:fPr><m:num>{}</m:num><m:den>{}</m:den></m:f></m:e></m:d>"#,
                self.group()?,
                self.group()?
            ),
            "sqrt" => {
                self.skip();
                let deg = if self.take("[") {
                    let (src, _) = self.rest().split_once(']').ok_or("Missing matching ]")?;
                    self.pos += src.len() + 1;
                    Parser::new(src, self.depth).sequence(Stop::Eof)?
                } else {
                    String::new()
                };
                let inner = self.group()?;
                if deg.is_empty() {
                    format!(
                        r#"<m:rad><m:radPr><m:degHide m:val="1"/></m:radPr><m:deg/><m:e>{inner}</m:e></m:rad>"#
                    )
                } else {
                    format!("<m:rad><m:deg>{deg}</m:deg><m:e>{inner}</m:e></m:rad>")
                }
            }
            "overline" | "underline" => {
                let pos = if name == "overline" { "top" } else { "bot" };
                format!(
                    r#"<m:bar><m:barPr><m:pos m:val="{pos}"/></m:barPr><m:e>{}</m:e></m:bar>"#,
                    self.group()?
                )
            }
            "underbrace" | "overbrace" => {
                let (glyph, pos) = if name == "underbrace" {
                    ("⏟", "bot")
                } else {
                    ("⏞", "top")
                };
                format!(
                    r#"<m:groupChr><m:groupChrPr><m:chr m:val="{glyph}"/><m:pos m:val="{pos}"/></m:groupChrPr><m:e>{}</m:e></m:groupChr>"#,
                    self.group()?
                )
            }
            "mathbb" | "mathcal" | "mathfrak" | "mathsf" | "mathtt" => {
                run(&styled_math_text(name, self.brace_text()?)?, false)?
            }
            "mathbf" | "boldsymbol" | "mathit" | "mathrm" => style(
                &self.group()?,
                match name {
                    "mathit" => "i",
                    "mathrm" => "p",
                    _ => "b",
                },
            ),
            "mathnormal" => self.group()?,
            "text" | "operatorname" => {
                static ESCAPE: LazyLock<Regex> =
                    LazyLock::new(|| Regex::new(r"\\([{}%&$#_^])").unwrap());
                run(&ESCAPE.replace_all(self.brace_text()?, "$1"), true)?
            }
            "lim" | "limsup" | "liminf" | "argmax" | "argmin" => {
                self.skip();
                let x = run(name, true)?;
                if self.take("_") {
                    format!(
                        "<m:limLow><m:e>{x}</m:e><m:lim>{}</m:lim></m:limLow>",
                        self.group()?
                    )
                } else {
                    x
                }
            }
            "left" => {
                let beg = self.delim()?;
                let body = self.sequence(Stop::Right)?;
                if !self.right() {
                    return Err("\\left is missing a matching \\right".into());
                }
                self.pos += "\\right".len();
                wrap(&body, beg, self.delim()?)?
            }
            "substack" => {
                let mut p = Parser::new(self.brace_text()?, self.depth);
                let mut x = "<m:m>".to_owned();
                while !p.rest().is_empty() {
                    let row = p.sequence(Stop::Row)?;
                    x += &format!("<m:mr><m:e>{row}</m:e></m:mr>");
                    if !p.take("\\\\") {
                        break;
                    }
                }
                x + "</m:m>"
            }
            "begin" => {
                let env = self.brace_text()?;
                self.matrix(env)?
            }
            "displaystyle" | "textstyle" | "scriptstyle" | "scriptscriptstyle" => String::new(),
            "\\" => return Err("\\\\ is only allowed inside matrix environments".into()),
            "|" => run("‖", false)?,
            n if !n.is_empty() && "{}%&$#_^".contains(n) => run(n, false)?,
            _ => {
                let spacing = match name {
                    "," | "thinspace" => 40,
                    ":" | "medspace" => 53,
                    ";" | "thickspace" => 67,
                    "!" => -40,
                    " " => 80,
                    "enspace" => 120,
                    "quad" => 240,
                    "qquad" => 480,
                    _ => return Err(format!("Unsupported command: \\{name}")),
                };
                format!(
                    "<m:r><w:rPr><w:spacing w:val=\"{spacing}\"/></w:rPr><m:t>\u{200b}</m:t></m:r>"
                )
            }
        })
    }
}
pub fn latex_to_omml(latex: &str) -> Result<String, LatexError> {
    Parser::new(latex, 0).sequence(Stop::Eof)
}
pub fn math_paragraph_xml(omml: &str, align: &str) -> Result<String, String> {
    let val = attr(if align.is_empty() { "center" } else { align })?;
    let jc = if val == "center" {
        String::new()
    } else {
        format!(r#"<w:pPr><w:jc w:val="{val}"/></w:pPr>"#)
    };
    Ok(format!(
        r#"<w:p>{jc}<m:oMathPara><m:oMathParaPr><m:jc m:val="{val}"/></m:oMathParaPr><m:oMath>{omml}</m:oMath></m:oMathPara></w:p>"#
    ))
}
