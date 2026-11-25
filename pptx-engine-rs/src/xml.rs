use roxmltree::Node;
use serde_json::{json, Value};

pub const P: &str = "http://schemas.openxmlformats.org/presentationml/2006/main";
pub const A: &str = "http://schemas.openxmlformats.org/drawingml/2006/main";
pub const R: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
pub const REL: &str = "http://schemas.openxmlformats.org/package/2006/relationships";
pub fn is(node: Node<'_, '_>, namespace: &str, name: &str) -> bool {
    node.is_element()
        && node.tag_name().namespace() == Some(namespace)
        && node.tag_name().name() == name
}
pub fn child<'a, 'i>(node: Node<'a, 'i>, namespace: &str, name: &str) -> Option<Node<'a, 'i>> {
    node.children().find(|n| is(*n, namespace, name))
}
pub fn descendant<'a, 'i>(node: Node<'a, 'i>, namespace: &str, name: &str) -> Option<Node<'a, 'i>> {
    node.descendants().find(|n| is(*n, namespace, name))
}
pub fn raw<'a>(source: &'a str, node: Node<'_, '_>) -> &'a str {
    &source[node.range()]
}
pub fn esc(value: &str) -> String {
    value
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
pub fn attr(value: &str) -> String {
    esc(value).replace('"', "&quot;").replace('\'', "&apos;")
}
pub fn number(obj: &Value, name: &str, default: i64) -> i64 {
    obj[name].as_i64().unwrap_or(default)
}
// Python's bool(value) semantics for values accepted by the original untyped API.
pub fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(number) => number.as_f64().is_some_and(|v| v != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(items) => !items.is_empty(),
        Value::Object(items) => !items.is_empty(),
    }
}
pub fn flag(obj: &Value, name: &str, default: bool) -> bool {
    obj.get(name).map(truthy).unwrap_or(default)
}
pub fn str_(obj: &Value, name: &str, default: &str) -> String {
    obj[name].as_str().unwrap_or(default).into()
}
pub fn transform_default() -> Value {
    json!({"offset":{"x":0,"y":0,"cx":0,"cy":0},"rot":0,"flip_h":false,"flip_v":false})
}
pub fn text_body(value: &str) -> Value {
    json!({"paragraphs":[{"runs":[{"text":value}],"align":null,"level":null,"line_height":null,"line_exact":null,"space_before":null,"space_after":null,"mar_l":null,"indent":null,"bullet":null}],"anchor":null,"insets":null,"autofit":null,"wrap":null,"font_scale":null})
}
pub fn default_element(id: &str, kind: &str, name: &str, transform: Value) -> Value {
    json!({"id":id,"type":kind,"anchor":{"original_xml":"","gap_after":""},"transform":transform,"name":name,"descr":null,
    "placeholder":null,"preset_geometry":null,"adjust":{},"fill":null,"stroke":null,"text":null,"media_ref":null,
    "media_r_id":null,"src_rect":null,"opacity":null,"children":[],"child_offset":null,"col_widths":[],"row_heights":[],
    "rows":[],"chart":null,"kind":null,"dirty":true})
}
pub fn transform_from(input: &Value) -> Value {
    let mut tr = transform_default();
    for key in ["x", "y", "cx", "cy"] {
        tr["offset"][key] = json!(number(input, key, 0));
    }
    tr["rot"] = json!(number(input, "rot", 0));
    for key in ["flip_h", "flip_v"] {
        tr[key] = json!(flag(input, key, false));
    }
    tr
}
pub fn xfrm(xml: &Value, child_offset: &Value) -> String {
    let loc = &xml["offset"];
    let x = number(loc, "x", 0);
    let y = number(loc, "y", 0);
    let cx = number(loc, "cx", 0);
    let cy = number(loc, "cy", 0);
    let rot = number(xml, "rot", 0);
    let rotate = if rot != 0 {
        format!(" rot=\"{rot}\"")
    } else {
        String::new()
    };
    let fh = if flag(xml, "flip_h", false) {
        " flipH=\"1\""
    } else {
        ""
    };
    let fv = if flag(xml, "flip_v", false) {
        " flipV=\"1\""
    } else {
        ""
    };
    let offset = if child_offset.is_object() {
        format!(
            "<a:chOff x=\"{}\" y=\"{}\"/><a:chExt cx=\"{}\" cy=\"{}\"/>",
            number(child_offset, "x", 0),
            number(child_offset, "y", 0),
            number(child_offset, "cx", cx),
            number(child_offset, "cy", cy)
        )
    } else {
        String::new()
    };
    format!("<a:xfrm{rotate}{fh}{fv}><a:off x=\"{x}\" y=\"{y}\"/><a:ext cx=\"{cx}\" cy=\"{cy}\"/>{offset}</a:xfrm>")
}
pub fn parse_transform(node: Node<'_, '_>) -> Value {
    let mut v = transform_default();
    if let Some(x) = descendant(node, A, "xfrm").or_else(|| descendant(node, P, "xfrm")) {
        if let Some(o) = child(x, A, "off") {
            for n in ["x", "y"] {
                v["offset"][n] = json!(o
                    .attribute(n)
                    .and_then(|x| x.parse::<i64>().ok())
                    .unwrap_or(0));
            }
        }
        if let Some(o) = child(x, A, "ext") {
            for n in ["cx", "cy"] {
                v["offset"][n] = json!(o
                    .attribute(n)
                    .and_then(|x| x.parse::<i64>().ok())
                    .unwrap_or(0));
            }
        }
        v["rot"] = json!(x
            .attribute("rot")
            .and_then(|s| s.parse::<i64>().ok())
            .unwrap_or(0));
        v["flip_h"] = json!(matches!(x.attribute("flipH"), Some("1" | "true")));
        v["flip_v"] = json!(matches!(x.attribute("flipV"), Some("1" | "true")));
    }
    v
}
