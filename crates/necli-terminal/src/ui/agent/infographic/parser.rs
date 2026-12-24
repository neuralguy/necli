use serde_json::Value;
use std::collections::BTreeMap;

pub(super) struct Node<'a> {
    pub name: &'a str,
    pub props: BTreeMap<&'a str, Value>,
    pub children: Vec<Node<'a>>,
    pub text: &'a str,
}

struct Parser<'a> {
    rest: &'a str,
    remaining: usize,
    preview: bool,
}

fn printable(value: &Value) -> bool {
    match value {
        Value::Array(values) => values.len() <= 2048 && values.iter().all(printable),
        Value::String(s) => s.len() <= 1024 && !s.chars().any(char::is_control),
        Value::Number(_) | Value::Bool(_) => true,
        _ => false,
    }
}

impl<'a> Parser<'a> {
    fn take(&mut self, token: &str) -> bool {
        if let Some(rest) = self.rest.strip_prefix(token) {
            self.rest = rest;
            true
        } else {
            false
        }
    }

    fn name(&mut self) -> Option<&'a str> {
        let len = self
            .rest
            .bytes()
            .take_while(u8::is_ascii_alphanumeric)
            .count();
        let (name, rest) = self.rest.split_at(len);
        self.rest = rest;
        (!name.is_empty()).then_some(name)
    }

    fn literal(&mut self) -> Option<Value> {
        self.rest = self.rest.trim_start();
        let mut stream = serde_json::Deserializer::from_str(self.rest).into_iter::<Value>();
        let value = stream.next()?.ok()?;
        self.rest = &self.rest[stream.byte_offset()..];
        printable(&value).then_some(value)
    }

    fn value(&mut self) -> Option<Value> {
        self.rest = self.rest.trim_start();
        let braces = self.take("{");
        if !braces && !self.rest.starts_with('"') {
            return None;
        }
        let value = self.literal()?;
        if braces {
            self.rest = self.rest.trim_start();
            if !self.take("}") {
                return None;
            }
        }
        Some(value)
    }

    fn separator(&mut self, token: &str) -> bool {
        self.rest = self.rest.trim_start();
        self.take(token)
    }

    fn comparison_side(&mut self, depth: usize) -> Option<Node<'a>> {
        if depth + 2 > 12 || !self.separator("{") || !self.separator("[") {
            return None;
        }
        self.remaining = self.remaining.checked_sub(1)?;
        let mut children = Vec::new();
        loop {
            if !self.separator("{") {
                return None;
            }
            self.remaining = self.remaining.checked_sub(1)?;
            let mut props = BTreeMap::new();
            loop {
                self.rest = self.rest.trim_start();
                let quoted = self.take("\"");
                let key = self.name()?;
                if !matches!(key, "label" | "value")
                    || (quoted && !self.take("\""))
                    || !self.separator(":")
                    || props.insert(key, self.literal()?).is_some()
                {
                    return None;
                }
                if !self.separator(",") {
                    break;
                }
            }
            if !self.separator("}") {
                return None;
            }
            children.push(Node {
                name: "KeyValue",
                props,
                children: Vec::new(),
                text: "",
            });
            if !self.separator(",") {
                break;
            }
        }
        if !self.separator("]") || !self.separator("}") {
            return None;
        }
        Some(Node {
            name: "Column",
            props: BTreeMap::new(),
            children,
            text: "",
        })
    }

    fn node(&mut self, depth: usize) -> Option<Node<'a>> {
        if depth > 12 || !self.take("<") {
            return None;
        }
        self.remaining = self.remaining.checked_sub(1)?;
        let mut node = Node {
            name: self.name()?,
            props: BTreeMap::new(),
            children: Vec::new(),
            text: "",
        };
        let mut sides = [None, None];
        loop {
            let before = self.rest;
            self.rest = self.rest.trim_start();
            if self.take("/>") {
                if sides.iter().any(Option::is_some) {
                    let [left, right] = sides;
                    node.children = vec![left?, right?];
                }
                return Some(node);
            }
            if self.take(">") {
                if sides.iter().any(Option::is_some) {
                    return None;
                }
                break;
            }
            if before.len() == self.rest.len() {
                return None;
            }
            let key = self.name()?;
            if !self.separator("=") {
                return None;
            }
            if node.name == "Comparison" && matches!(key, "left" | "right") {
                let side = &mut sides[usize::from(key == "right")];
                if side.replace(self.comparison_side(depth)?).is_some() {
                    return None;
                }
            } else if node.props.insert(key, self.value()?).is_some() {
                return None;
            }
        }
        let close = format!("</{}>", node.name);
        if matches!(node.name, "Code" | "Diff" | "Log" | "Math") {
            let (body, rest) = self.rest.split_once(&close)?;
            node.text = body.trim_matches('\n');
            self.rest = rest;
            return Some(node);
        }
        loop {
            self.rest = self.rest.trim_start();
            if self.take(&close) {
                return Some(node);
            }
            if self.rest.starts_with('<') {
                if let Some(child) = self.node(depth + 1) {
                    node.children.push(child);
                    continue;
                }
                if !self.preview {
                    return None;
                }
                self.rest = "";
            }
            if self.preview && self.rest.is_empty() && !node.children.is_empty() {
                return Some(node);
            }
            if node.children.is_empty() {
                let (body, rest) = self.rest.split_once(&close)?;
                node.text = body.trim();
                self.rest = rest;
                return Some(node);
            } else {
                return None;
            }
        }
    }
}

pub(super) fn parse(source: &str, preview: bool) -> Option<Vec<Node<'_>>> {
    if source.len() > 65536
        || source
            .chars()
            .any(|c| c.is_control() && !matches!(c, '\n' | '\t'))
    {
        return None;
    }
    let mut parser = Parser {
        rest: source.trim(),
        remaining: 256,
        preview,
    };
    let mut nodes = Vec::new();
    while !parser.rest.is_empty() {
        match parser.node(0) {
            Some(node) => nodes.push(node),
            None if preview => break,
            None => return None,
        }
        parser.rest = parser.rest.trim_start();
    }
    (!nodes.is_empty()).then_some(nodes)
}
