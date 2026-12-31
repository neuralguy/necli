use super::{
    create::Item,
    typeset::{self, num, Fonts},
};
use crate::docx::mathml::{latex_to_omml, omml_to_mathml};
use serde_json::{json, Value};

#[derive(Default)]
struct Math {
    w: f32,
    up: f32,
    down: f32,
    items: Vec<Item>,
}
impl Math {
    fn add(&mut self, child: Self, x: f32, y: f32) {
        self.w = self.w.max(x + child.w);
        self.up = self.up.max(child.up - y);
        self.down = self.down.max(y + child.down);
        let mut group = Item::group("math", child.items);
        group.spec["x"] = x.into();
        group.spec["y"] = y.into();
        self.items.push(group);
    }
    fn bar(&mut self, x: f32, y: f32) {
        self.items.push(Item::raw(
            json!({"type":"line","x":x,"x2":self.w,"y":y,"y2":y,"thickness":0.7}),
        ));
    }
}
fn token(fonts: &mut Fonts, text: &str, size: f32) -> Result<Math, String> {
    if matches!(text, "" | "\u{2061}" | "\u{2062}") {
        return Ok(Math::default());
    }
    let v = json!({"type":"text","text":text,"size":size,"x":0,"y":0});
    let lines = typeset::layout(fonts, &v, 14400., 1, 1)?;
    Ok(Math {
        w: lines[0].width,
        up: lines[0].ascent,
        down: lines[0].descent,
        items: vec![Item::text(v, lines)],
    })
}
fn build(
    fonts: &mut Fonts,
    node: roxmltree::Node<'_, '_>,
    size: f32,
    depth: usize,
) -> Result<Math, String> {
    if depth > 40 {
        return Err("Formula nesting exceeds 40".into());
    }
    let kind = node.tag_name().name();
    let mut result = Math::default();
    let children = node
        .children()
        .filter(|n| n.is_element())
        .collect::<Vec<_>>();
    let mut child = |i: usize, scale: f32| {
        build(
            fonts,
            *children.get(i).ok_or("Missing formula argument")?,
            (scale * size).max(4.),
            depth + 1,
        )
    };
    match kind {
        "mi" | "mo" | "mn" | "mtext" | "ms" => {
            return token(fonts, node.text().unwrap_or_default(), size)
        }
        "math" | "mrow" | "mstyle" => {
            for i in 0..children.len() {
                result.add(child(i, 1.)?, result.w, 0.)
            }
        }
        "mfrac" => {
            let a = child(0, 0.86)?;
            let b = child(1, 0.86)?;
            let w = a.w.max(b.w) + 4.;
            let shift = -size * 0.25;
            let (ax, ay, bx, by) = (
                (w - a.w) * 0.5,
                shift - a.down - 2.,
                (w - b.w) * 0.5,
                shift + b.up + 2.,
            );
            result.add(a, ax, ay);
            result.add(b, bx, by);
            result.w = w;
            result.bar(0., shift);
        }
        "msqrt" | "mroot" => {
            let body = child(0, 1.)?;
            if kind == "mroot" {
                result.add(child(1, 0.55)?, 0., -size * 0.5)
            }
            let root = token(fonts, "√", size.max(body.up + body.down))?;
            result.add(root, result.w, 0.);
            let x = result.w;
            result.add(body, x, 0.);
            result.up += 1.;
            result.bar(x, -result.up);
        }
        "msup" | "msub" | "msubsup" | "mover" | "munder" | "munderover" => {
            let base = child(0, 1.)?;
            let (w, up, down) = (base.w, base.up, base.down);
            result.add(base, 0., 0.);
            for i in 1..children.len() {
                let part = child(i, 0.7)?;
                let above = kind == "msup" || kind == "mover" || i == 2;
                let (x, y) = if kind.starts_with("ms") {
                    (w, if above { -size * 0.5 } else { size * 0.28 })
                } else {
                    (
                        ((w - part.w) * 0.5).max(0.),
                        if above {
                            -up - part.down
                        } else {
                            down + part.up
                        },
                    )
                };
                result.add(part, x, y);
            }
        }
        _ => return Err(format!("Unsupported formula construct: {kind}")),
    }
    Ok(result)
}
pub(super) fn compose(fonts: &mut Fonts, spec: &Value, width: f32) -> Result<(Item, f32), String> {
    let latex = spec["latex"].as_str().unwrap();
    let math = omml_to_mathml(&latex_to_omml(latex)?)?;
    let doc = roxmltree::Document::parse(&math).map_err(|e| e.to_string())?;
    let formula = build(fonts, doc.root_element(), num(spec, "size", 16.), 0)?;
    if formula.w > width {
        return Err("Formula wider than content area".into());
    }
    let mut inner = Item::group("math", formula.items);
    inner.spec["x"] = ((width - formula.w) * 0.5).into();
    inner.spec["y"] = formula.up.into();
    let mut item = Item::group("formula", vec![inner]);
    item.spec["alt"] = latex.into();
    Ok((item, formula.up + formula.down))
}
