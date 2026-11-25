use crate::xml::escape_text;
use roxmltree::Node;
const NS: &str = "http://schemas.openxmlformats.org/officeDocument/2006/math";

fn tag(node: Node<'_, '_>, name: &str) -> bool {
    node.is_element() && node.tag_name().namespace() == Some(NS) && node.tag_name().name() == name
}
fn child<'a, 'input>(node: Node<'a, 'input>, name: &str) -> Option<Node<'a, 'input>> {
    node.children().find(|n| tag(*n, name))
}
fn prop<'a, 'input>(node: Node<'a, 'input>, pr: &str, name: &str) -> Option<&'a str> {
    child(node, pr)
        .and_then(|p| child(p, name))
        .and_then(|n| n.attribute((NS, "val")).or_else(|| n.attribute("val")))
}
fn children(node: Node<'_, '_>) -> String {
    node.children()
        .filter(|n| n.is_element() && !n.tag_name().name().ends_with("Pr"))
        .map(render)
        .collect::<String>()
}
fn slot(node: Node<'_, '_>, name: &str) -> String {
    format!(
        "<mrow>{}</mrow>",
        child(node, name).map(children).unwrap_or_default()
    )
}
fn mo(value: &str, attrs: &str) -> String {
    format!("<mo{attrs}>{}</mo>", escape_text(value))
}
fn text(value: &str, plain: bool) -> String {
    if plain {
        return if value.is_empty() {
            String::new()
        } else {
            format!("<mi>{}</mi>", escape_text(value))
        };
    }
    let chars = value.chars().collect::<Vec<_>>();
    let mut out = String::new();
    let mut idx = 0usize;
    const OPERATORS: &str = "+-−=<>±∓×÷·⋅∙*/!%&|,;:()[]{}′″∞→←↔⇒⇐⇔∈∉⊂⊃∪∩∀∃∧∨¬≤≥≠≈≡∼∝⊥∥°∂∇";
    while idx < chars.len() {
        let ch = chars[idx];
        if "0123456789.".contains(ch) {
            let mut number = String::new();
            while idx < chars.len() && "0123456789.".contains(chars[idx]) {
                number.push(chars[idx]);
                idx += 1
            }
            out.push_str(&format!("<mn>{number}</mn>"));
            continue;
        }
        if (ch.is_ascii_alphabetic()) || ('\u{0370}'..='\u{03ff}').contains(&ch) {
            out.push_str(&format!("<mi>{}</mi>", escape_text(&ch.to_string())));
        } else if ch == ' ' {
        } else if OPERATORS.contains(ch) {
            let attr = if "()[]{}|".contains(ch) {
                " stretchy=\"false\""
            } else {
                ""
            };
            out.push_str(&mo(&ch.to_string(), attr));
        } else {
            out.push_str(&format!("<mtext>{}</mtext>", escape_text(&ch.to_string())));
        }
        idx += 1;
    }
    out
}
fn run(node: Node<'_, '_>) -> String {
    let plain = prop(node, "rPr", "sty") == Some("p")
        || child(node, "rPr").and_then(|pr| child(pr, "nor")).is_some();
    node.children()
        .filter(|n| tag(*n, "t"))
        .map(|n| text(n.text().unwrap_or(""), plain))
        .collect()
}
fn render(node: Node<'_, '_>) -> String {
    let kind = node.tag_name().name();
    match kind {
        "r" => run(node),
        "f" => {
            let style = prop(node, "fPr", "type");
            let attrs = if style == Some("noBar") {
                " linethickness=\"0\""
            } else if matches!(style, Some("lin" | "skw")) {
                " bevelled=\"true\""
            } else {
                ""
            };
            format!(
                "<mfrac{attrs}>{}{}</mfrac>",
                slot(node, "num"),
                slot(node, "den")
            )
        }
        "sSup" => format!("<msup>{}{}</msup>", slot(node, "e"), slot(node, "sup")),
        "sSub" => format!("<msub>{}{}</msub>", slot(node, "e"), slot(node, "sub")),
        "sSubSup" => format!(
            "<msubsup>{}{}{}</msubsup>",
            slot(node, "e"),
            slot(node, "sub"),
            slot(node, "sup")
        ),
        "rad" => {
            let inner = slot(node, "e");
            if prop(node, "radPr", "degHide").is_some_and(|v| !matches!(v, "0" | "false" | "off"))
                || child(node, "deg").is_none()
            {
                format!("<msqrt>{inner}</msqrt>")
            } else {
                format!("<mroot>{inner}{}</mroot>", slot(node, "deg"))
            }
        }
        "d" => {
            let beg = prop(node, "dPr", "begChr")
                .filter(|s| !s.is_empty())
                .unwrap_or("(");
            let end = prop(node, "dPr", "endChr")
                .filter(|s| !s.is_empty())
                .unwrap_or(")");
            let sep = prop(node, "dPr", "sepChr").unwrap_or("|");
            let segments = node
                .children()
                .filter(|n| tag(*n, "e"))
                .map(|n| format!("<mrow>{}</mrow>", children(n)))
                .collect::<Vec<_>>();
            let sep = if sep.is_empty() {
                String::new()
            } else {
                mo(sep, "")
            };
            let body = segments.join(&sep);
            format!(
                "<mrow>{}{body}{}</mrow>",
                if beg.is_empty() {
                    String::new()
                } else {
                    mo(beg, " stretchy=\"true\"")
                },
                if end.is_empty() {
                    String::new()
                } else {
                    mo(end, " stretchy=\"true\"")
                }
            )
        }
        "nary" => {
            let character = prop(node, "naryPr", "chr").unwrap_or("∫");
            let location = prop(node, "naryPr", "limLoc").unwrap_or(if character == "∫" {
                "subSup"
            } else {
                "undOvr"
            });
            let sub_hidden = prop(node, "naryPr", "subHide")
                .is_some_and(|v| !matches!(v, "0" | "false" | "off"));
            let sup_hidden = prop(node, "naryPr", "supHide")
                .is_some_and(|v| !matches!(v, "0" | "false" | "off"));
            let op = mo(character, " stretchy=\"false\"");
            let scripted = match (sub_hidden, sup_hidden, location == "undOvr") {
                (false, false, true) => format!(
                    "<munderover>{op}{}{}</munderover>",
                    slot(node, "sub"),
                    slot(node, "sup")
                ),
                (false, false, false) => format!(
                    "<msubsup>{op}{}{}</msubsup>",
                    slot(node, "sub"),
                    slot(node, "sup")
                ),
                (false, true, true) => format!("<munder>{op}{}</munder>", slot(node, "sub")),
                (false, true, false) => format!("<msub>{op}{}</msub>", slot(node, "sub")),
                (true, false, true) => format!("<mover>{op}{}</mover>", slot(node, "sup")),
                (true, false, false) => format!("<msup>{op}{}</msup>", slot(node, "sup")),
                _ => op,
            };
            format!("<mrow>{scripted}{}</mrow>", slot(node, "e"))
        }
        "func" => format!(
            "<mrow>{}<mo>\u{2061}</mo>{}</mrow>",
            slot(node, "fName"),
            slot(node, "e")
        ),
        "limLow" => format!("<munder>{}{}</munder>", slot(node, "e"), slot(node, "lim")),
        "limUpp" => format!("<mover>{}{}</mover>", slot(node, "e"), slot(node, "lim")),
        "acc" => {
            let chr = prop(node, "accPr", "chr").unwrap_or("\u{0302}");
            format!(
                "<mover accent=\"true\">{}{}</mover>",
                slot(node, "e"),
                mo(chr, "")
            )
        }
        "bar" => {
            let pos = prop(node, "barPr", "pos").unwrap_or("bot");
            let (line, markup) = if pos == "top" {
                ("¯", "mover")
            } else {
                ("_", "munder")
            };
            format!(
                "<{markup}>{}{}</{markup}>",
                slot(node, "e"),
                mo(line, " stretchy=\"true\"")
            )
        }
        "m" => {
            let mut rows = String::new();
            for row in node.children().filter(|n| tag(*n, "mr")) {
                rows.push_str("<mtr>");
                for cell in row.children().filter(|n| tag(*n, "e")) {
                    rows.push_str(&format!("<mtd><mrow>{}</mrow></mtd>", children(cell)));
                }
                rows.push_str("</mtr>");
            }
            format!("<mtable>{rows}</mtable>")
        }
        "box" | "borderBox" | "phant" => slot(node, "e"),
        "t" => text(node.text().unwrap_or(""), false),
        _ => children(node),
    }
}
pub fn omml_to_mathml(input: &str) -> Result<String, String> {
    // Office Math may contain more than one oMath element in a paragraph.
    // Preserve each as a separate display MathML expression.
    let wrapped = format!("<root xmlns:m=\"{NS}\">{input}</root>");
    let doc = roxmltree::Document::parse(&wrapped).map_err(|err| err.to_string())?;
    let outer = doc.root_element();
    let math_nodes = outer
        .descendants()
        .filter(|node| tag(*node, "oMath"))
        .collect::<Vec<_>>();
    let mut expressions = String::new();

    if math_nodes.is_empty() {
        let body = children(outer);
        if !body.is_empty() {
            expressions.push_str(&format!(
                "<math xmlns=\"http://www.w3.org/1998/Math/MathML\" display=\"block\"><mrow>{body}</mrow></math>"
            ));
        }
    } else {
        for node in math_nodes {
            let body = children(node);
            if !body.is_empty() {
                expressions.push_str(&format!(
                    "<math xmlns=\"http://www.w3.org/1998/Math/MathML\" display=\"block\"><mrow>{body}</mrow></math>"
                ));
            }
        }
    }
    Ok(expressions)
}
