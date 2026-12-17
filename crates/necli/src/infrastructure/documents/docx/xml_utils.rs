//! Prefix-preserving, ordered XML nodes. Fragments cut out of document.xml
//! inherit their namespace bindings, so retain names without re-binding them.
use indexmap::IndexMap;
use quick_xml::{events::Event, Reader};
use regex::Regex;
use std::sync::LazyLock;
pub const EMU_PER_PX: i64 = 9525;
#[derive(Clone, Debug, Default, PartialEq)]
pub struct XNode {
    pub name: String,
    pub attrs: IndexMap<String, String>,
    pub children: Vec<XNode>,
    pub data: Option<String>,
    /// UTF-8 byte positions in the original document, for surgical patches.
    pub start: usize,
    pub open_end: usize,
    pub end: usize,
}
impl XNode {
    pub fn raw<'s>(&self, s: &'s str) -> &'s str {
        &s[self.start..self.end]
    }
    pub fn attr(&self, key: &str) -> Option<&str> {
        self.attrs.get(key).map(String::as_str)
    }
    pub fn num(&self, key: &str) -> Option<i64> {
        self.attr(key)?.trim().parse().ok()
    }
    pub fn child(&self, name: &str) -> Option<&Self> {
        self.children.iter().find(|c| c.name == name)
    }
    pub fn path(&self, path: &str) -> Option<&Self> {
        path.split('/').try_fold(self, |cur, k| cur.child(k))
    }
    pub fn val(&self, name: &str) -> Option<&str> {
        self.path(name)?.attr("w:val")
    }
    pub fn tags(&self) -> impl Iterator<Item = &Self> {
        self.children.iter().filter(|c| !c.name.is_empty())
    }
    pub fn named<'a>(&'a self, name: &'a str) -> impl Iterator<Item = &'a Self> {
        self.children.iter().filter(move |c| c.name == name)
    }
    pub fn deep(&self, name: &str) -> Option<&Self> {
        self.tags().find_map(|c| {
            if c.name == name {
                Some(c)
            } else {
                c.deep(name)
            }
        })
    }
    pub fn all(&self, name: &str) -> Vec<&Self> {
        self.all_except(name, &[])
    }
    pub fn all_except(&self, name: &str, except: &[&str]) -> Vec<&Self> {
        fn visit<'a>(n: &'a XNode, name: &str, except: &[&str], out: &mut Vec<&'a XNode>) {
            for c in n.tags() {
                if except.contains(&c.name.as_str()) {
                    continue;
                }
                if c.name == name {
                    out.push(c)
                }
                visit(c, name, except, out)
            }
        }
        let mut out = Vec::new();
        visit(self, name, except, &mut out);
        out
    }
    pub fn text(&self) -> String {
        let mut out = String::new();
        self.append_text(&mut out);
        out
    }
    fn append_text(&self, out: &mut String) {
        if let Some(s) = &self.data {
            out.push_str(s)
        }
        for n in &self.children {
            n.append_text(out)
        }
    }
    pub fn prop(&self, name: &str) -> bool {
        self.child(name).is_some_and(|c| {
            !matches!(
                c.attr("w:val").unwrap_or("1").to_ascii_lowercase().as_str(),
                "0" | "false" | "none" | "off"
            )
        })
    }
}
pub fn parse(xml: &str) -> Result<Vec<XNode>, String> {
    let mut reader = Reader::from_str(xml);
    let mut stack: Vec<XNode> = Vec::new();
    let mut roots = Vec::new();
    loop {
        let start = reader.buffer_position() as usize;
        let ev = reader.read_event().map_err(|e| e.to_string())?;
        let end = reader.buffer_position() as usize;
        let node = match ev {
            Event::Start(ref e) | Event::Empty(ref e) => {
                let name = std::str::from_utf8(e.name().as_ref())
                    .map_err(|e| e.to_string())?
                    .to_owned();
                if !name.starts_with(|c: char| c == '_' || c == ':' || c.is_alphabetic()) {
                    return Err("invalid tag in document body".into());
                }
                let mut n = XNode {
                    name,
                    start,
                    open_end: end,
                    end,
                    ..Default::default()
                };
                for attr in e.attributes() {
                    let a = attr.map_err(|e| e.to_string())?;
                    let key = std::str::from_utf8(a.key.as_ref()).map_err(|e| e.to_string())?;
                    let val = std::str::from_utf8(a.value.as_ref())
                        .map_err(|e| e.to_string())?
                        .replace("\r\n", "\n")
                        .replace(['\t', '\n', '\r'], " ");
                    n.attrs.insert(
                        key.to_owned(),
                        quick_xml::escape::unescape(&val)
                            .map_err(|e| e.to_string())?
                            .into_owned(),
                    );
                }
                if matches!(ev, Event::Start(_)) {
                    if stack.len() >= 256 {
                        return Err("XML nesting exceeds 256 levels".into());
                    }
                    stack.push(n);
                    continue;
                }
                n
            }
            Event::End(_) => {
                let mut n = stack.pop().ok_or("unexpected closing tag")?;
                n.end = end;
                n
            }
            Event::Text(_) | Event::CData(_) | Event::GeneralRef(_) => {
                let value = match ev {
                    Event::CData(e) => e.xml10_content().map_err(|e| e.to_string())?.into_owned(),
                    Event::Text(e) => e.xml10_content().map_err(|e| e.to_string())?.into_owned(),
                    _ => quick_xml::escape::unescape(&xml[start..end])
                        .map_err(|e| e.to_string())?
                        .into_owned(),
                };
                if stack.is_empty() {
                    if !value
                        .trim_matches([' ', '\t', '\r', '\n', '\u{feff}'])
                        .is_empty()
                    {
                        return Err("text outside XML root".into());
                    }
                    continue;
                }
                XNode {
                    data: Some(value),
                    start,
                    open_end: start,
                    end,
                    ..Default::default()
                }
            }
            Event::DocType(_) => return Err("DOCTYPE is not supported in Office XML".into()),
            Event::Eof => break,
            _ => continue,
        };
        if let Some(parent) = stack.last_mut() {
            parent.children.push(node)
        } else {
            roots.push(node)
        }
    }
    if !stack.is_empty() {
        return Err("document body is not closed".into());
    }
    if roots.len() != 1 {
        return Err("expected one XML root".into());
    }
    Ok(roots)
}
pub fn root(xml: &str) -> Result<XNode, String> {
    parse(xml)?
        .pop()
        .ok_or_else(|| "expected one XML root".into())
}
pub fn name_of(node: &XNode) -> Option<&str> {
    (!node.name.is_empty()).then_some(&node.name)
}
pub fn children_of(node: &XNode) -> &[XNode] {
    &node.children
}
pub fn attrs_of(node: &XNode) -> &IndexMap<String, String> {
    &node.attrs
}
pub fn text_of(node: &XNode) -> String {
    node.text()
}
pub fn find_child<'a>(node: &'a XNode, name: &str) -> Option<&'a XNode> {
    node.child(name)
}
pub fn find_children<'a>(node: &'a XNode, name: &str) -> Vec<&'a XNode> {
    node.children.iter().filter(|n| n.name == name).collect()
}
pub fn children_through_sdt<'a>(node: &'a XNode, name: &str) -> Vec<&'a XNode> {
    let mut out = Vec::new();
    for c in node.tags() {
        if c.name == name {
            out.push(c)
        } else if c.name == "w:sdt" {
            if let Some(content) = c.child("w:sdtContent") {
                out.extend(children_through_sdt(content, name))
            }
        }
    }
    out
}
pub fn bool_prop(parent: &XNode, name: &str) -> bool {
    parent.prop(name)
}
pub fn underline_prop(parent: &XNode) -> bool {
    parent.prop("w:u")
}
fn illegal(c: char) -> bool {
    matches!(c,'\0'..='\u{8}'|'\u{b}'|'\u{c}'|'\u{e}'..='\u{1f}'|'\u{fffe}'|'\u{ffff}')
}
pub fn unescape_xml_text(text: &str) -> String {
    static NUM: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"&#(x[0-9A-Fa-f]+|[0-9]+);").unwrap());
    NUM.replace_all(text, |caps: &regex::Captures| {
        let v = &caps[1];
        let code = if let Some(s) = v.strip_prefix('x') {
            u32::from_str_radix(s, 16)
        } else {
            v.parse()
        };
        code.ok()
            .and_then(char::from_u32)
            .filter(|c| !illegal(*c))
            .map(|c| c.to_string())
            .unwrap_or_else(|| caps[0].to_owned())
    })
    .replace("&lt;", "<")
    .replace("&gt;", ">")
    .replace("&quot;", "\"")
    .replace("&apos;", "'")
    .replace("&amp;", "&")
}
pub fn escape_xml_text(text: &str) -> Result<String, String> {
    if let Some(c) = text.chars().find(|c| illegal(*c)) {
        return Err(format!(
            "text contains XML-illegal control character U+{:04X}",
            c as u32
        ));
    }
    Ok(text
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;"))
}
pub fn escape_xml_attr(text: &str) -> Result<String, String> {
    Ok(escape_xml_text(text)?
        .replace('"', "&quot;")
        .replace('\t', "&#9;")
        .replace('\n', "&#10;")
        .replace('\r', "&#13;"))
}
pub fn serialize_xnode(node: &XNode) -> Result<String, String> {
    if let Some(text) = &node.data {
        return escape_xml_text(text);
    }
    if node.name.is_empty() {
        return Ok(String::new());
    }
    let mut s = format!("<{}", node.name);
    for (k, v) in &node.attrs {
        s.push_str(&format!(" {k}=\"{}\"", escape_xml_attr(v)?))
    }
    let children = node
        .children
        .iter()
        .map(serialize_xnode)
        .collect::<Result<String, _>>()?;
    if children.is_empty() {
        s.push_str("/>")
    } else {
        s.push_str(&format!(">{children}</{}>", node.name))
    }
    Ok(s)
}
