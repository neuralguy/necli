//! Preserve untouched row and cell XML while reshaping a rectangular Word table.
use super::{
    generate::{table_cell_xml, RevisionContext},
    table_layout::{element_parts, patch_child, replace_child, Parts},
    xml_utils::root,
};
use serde_json::{json, Value};
use std::collections::BTreeMap;

#[derive(Clone, Debug)]
struct Rectangle {
    top: usize,
    bottom: usize,
    left: usize,
    right: usize,
    xml: String,
    continuations: Vec<Option<String>>,
}
impl Rectangle {
    fn covers(&self, r: usize, c: usize) -> bool {
        self.top <= r && r < self.bottom && self.left <= c && c < self.right
    }
    fn blank(
        row: usize,
        col: usize,
        widths: &[i64],
        content: Option<&Value>,
        ctx: &mut RevisionContext,
    ) -> Result<Self, String> {
        let empty = json!({"paras":[""]});
        let cell = content.filter(|v| !v.is_null()).unwrap_or(&empty);
        let span = cell["colSpan"].as_u64().unwrap_or(1) as usize;
        if span == 0 || span > widths.len() - col || cell.get("vMerge").is_some() {
            return Err("invalid inserted cell span. Use merge for vertical spans".into());
        }
        Ok(Self {
            top: row,
            bottom: row + 1,
            left: col,
            right: col + span,
            xml: table_cell_xml(cell, widths[col], ctx)?,
            continuations: vec![],
        })
    }
    fn shift(&mut self, row_axis: bool, insert: bool, index: usize) -> bool {
        let (a, b) = if row_axis {
            (&mut self.top, &mut self.bottom)
        } else {
            (&mut self.left, &mut self.right)
        };
        if insert {
            if *a >= index {
                *a += 1;
                *b += 1
            } else if *b > index {
                *b += 1;
                if row_axis {
                    let j = index - *a - 1;
                    self.continuations
                        .resize(self.continuations.len().max(j), None);
                    self.continuations.insert(j, None)
                }
            }
        } else if *a <= index && index < *b {
            if *b - *a == 1 {
                return false;
            }
            *b -= 1;
            if row_axis {
                let i = (index - *a).saturating_sub(1);
                if i < self.continuations.len() {
                    self.continuations.remove(i);
                }
            }
        } else if *a > index {
            *a -= 1;
            *b -= 1
        }
        true
    }
    fn materialize(
        &self,
        index: usize,
        widths: &[i64],
        ctx: &mut RevisionContext,
    ) -> Result<String, String> {
        let width = widths[self.left..self.right]
            .iter()
            .try_fold(0i64, |sum, w| sum.checked_add(*w))
            .ok_or("invalid column width")?;
        let master = index == self.top;
        let cell = if master {
            self.xml.clone()
        } else if let Some(Some(s)) = self.continuations.get(index - self.top - 1) {
            s.clone()
        } else {
            table_cell_xml(&json!({"paras":[""]}), width, ctx)?
        };
        patch_child(&cell, "w:tc", "w:tcPr", |props| {
            let mut p = element_parts(props, "w:tcPr")?;
            p.children
                .retain(|(n, _)| !matches!(n.as_str(), "w:tcW" | "w:gridSpan" | "w:vMerge"));
            let mut prefix = format!(r#"<w:tcW w:w="{width}" w:type="dxa"/>"#);
            let span = self.right - self.left;
            if span > 1 {
                prefix += &format!(r#"<w:gridSpan w:val="{span}"/>"#)
            }
            if self.bottom - self.top > 1 {
                prefix += if master {
                    r#"<w:vMerge w:val="restart"/>"#
                } else {
                    "<w:vMerge/>"
                }
            }
            p.children.insert(0, (String::new(), prefix));
            Ok(p.join())
        })
    }
}
fn coordinate(op: &Value, key: &str) -> Result<usize, String> {
    op[key]
        .as_u64()
        .and_then(|v| usize::try_from(v).ok())
        .ok_or_else(|| format!("invalid {key}"))
}
pub(super) fn reshape_table(
    xml: &str,
    operations: &[Value],
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    let mut table = element_parts(xml, "w:tbl")?;
    let raw = table
        .children
        .iter()
        .find(|(n, _)| n == "w:tblGrid")
        .map(|(_, x)| x)
        .ok_or("table structure edits require an explicit grid")?;
    let mut grid = element_parts(raw, "w:tblGrid")?;
    let mut widths = vec![];
    for (_, s) in grid.children.iter().filter(|(k, _)| k == "w:gridCol") {
        widths.push(root(s)?.num("w:w").unwrap_or(0))
    }
    if widths.is_empty() {
        return Err("table structure edits require an explicit grid".into());
    }
    let mut rows = Vec::<Parts>::new();
    let mut rects = Vec::<Rectangle>::new();
    let mut active = BTreeMap::<(usize, usize), usize>::new();
    for (tag, part) in &table.children {
        if matches!(tag.as_str(), "" | "w:tblPr" | "w:tblGrid") {
            continue;
        }
        if tag != "w:tr" {
            return Err("table structure edits do not support wrapped rows".into());
        }
        let mut row = element_parts(part, "w:tr")?;
        let ri = rows.len();
        let mut col = 0usize;
        let mut next = BTreeMap::new();
        for (name, cell) in &row.children {
            if matches!(name.as_str(), "" | "w:trPr" | "w:tblPrEx") {
                continue;
            }
            if name != "w:tc" {
                return Err("table structure edits do not support wrapped cells".into());
            }
            let n = root(cell)?;
            if n.path("w:tcPr/w:hMerge").is_some() {
                return Err(
                    "table structure edits require gridSpan instead of legacy hMerge".into(),
                );
            }
            let span = n
                .path("w:tcPr/w:gridSpan")
                .and_then(|v| v.num("w:val"))
                .unwrap_or(1);
            if span < 1 {
                return Err("invalid table grid span".into());
            }
            let end = col.checked_add(span as usize).ok_or("invalid grid span")?;
            let merge = n.path("w:tcPr/w:vMerge");
            if merge.is_some_and(|v| v.attr("w:val") != Some("restart")) {
                let id = *active
                    .get(&(col, end))
                    .ok_or("invalid vertical merge in table grid")?;
                let rect = &mut rects[id];
                rect.bottom += 1;
                rect.continuations.push(Some(cell.clone()));
                next.insert((col, end), id);
            } else {
                if merge.is_some() {
                    next.insert((col, end), rects.len());
                }
                rects.push(Rectangle {
                    top: ri,
                    bottom: ri + 1,
                    left: col,
                    right: end,
                    xml: cell.clone(),
                    continuations: vec![],
                });
            }
            col = end;
        }
        if col != widths.len() {
            return Err("table structure edits require rows spanning the complete grid".into());
        }
        row.children.retain(|(n, _)| n != "w:tc");
        rows.push(row);
        active = next;
    }
    for op in operations {
        let kind = op["op"].as_str().ok_or("missing structure operation")?;
        if matches!(
            kind,
            "insertRow" | "deleteRow" | "insertColumn" | "deleteColumn"
        ) {
            let row_axis = kind.ends_with("Row");
            let insert = kind.starts_with("insert");
            let count = if row_axis { rows.len() } else { widths.len() };
            let index = coordinate(op, "index")?;
            if index > count || (!insert && index == count) {
                return Err(format!("{kind} index is outside the table: {index}"));
            }
            if !insert && count == 1 {
                return Err("cannot delete the last row or column".into());
            }
            if insert {
                if row_axis {
                    rows.insert(index, element_parts("<w:tr></w:tr>", "w:tr")?)
                } else {
                    widths.insert(index, widths[index.saturating_sub(1)]);
                }
            } else if row_axis {
                rows.remove(index);
            } else {
                widths.remove(index);
            }
            rects.retain_mut(|r| r.shift(row_axis, insert, index));
            if insert {
                let count = if row_axis { widths.len() } else { rows.len() };
                let cells = op["cells"]
                    .as_array()
                    .map(Vec::as_slice)
                    .unwrap_or_default();
                if !cells.is_empty() && cells.len() != count {
                    return Err(format!(
                        "{kind} requires one supplied cell per intersecting grid position"
                    ));
                }
                for offset in 0..count {
                    let (r, c) = if row_axis {
                        (index, offset)
                    } else {
                        (offset, index)
                    };
                    if rects.iter().any(|e| e.covers(r, c)) {
                        if cells.get(offset).is_some_and(|v| !v.is_null()) {
                            return Err(
                                "cannot insert content into a position covered by a merge".into()
                            );
                        }
                    } else {
                        let cell = Rectangle::blank(r, c, &widths, cells.get(offset), ctx)?;
                        if cell.right > c + 1
                            && (!row_axis
                                || rects.iter().any(|e| {
                                    e.top <= r && r < e.bottom && e.left < cell.right && e.right > c
                                }))
                        {
                            return Err("inserted cell span overlaps another cell".into());
                        }
                        rects.push(cell);
                    }
                }
            }
            continue;
        }
        let top = coordinate(op, "row")?;
        let left = coordinate(op, "column")?;
        if top >= rows.len() || left >= widths.len() {
            return Err(format!("{kind} coordinates are outside the table"));
        }
        if kind == "merge" {
            let bottom = top.saturating_add(coordinate(op, "rowSpan")?);
            let right = left.saturating_add(coordinate(op, "colSpan")?);
            if bottom > rows.len() || right > widths.len() || bottom <= top || right <= left {
                return Err("merge extends beyond the table".into());
            }
            let intersects = |r: &Rectangle| {
                r.top < bottom && r.bottom > top && r.left < right && r.right > left
            };
            let mut selected = rects
                .iter()
                .filter(|r| intersects(r))
                .cloned()
                .collect::<Vec<_>>();
            if selected
                .iter()
                .any(|r| r.top < top || r.left < left || r.bottom > bottom || r.right > right)
            {
                return Err("merge intersects part of an existing merged cell".into());
            }
            selected.sort_by_key(|r| (r.top, r.left));
            let mut leading = selected.first().ok_or("merge target missing")?.clone();
            let mut content = String::new();
            for (i, r) in selected.iter().enumerate() {
                for frag in std::iter::once(&r.xml)
                    .skip(usize::from(i == 0))
                    .chain(r.continuations.iter().flatten())
                {
                    for (n, x) in element_parts(frag, "w:tc")?.children {
                        if !matches!(n.as_str(), "" | "w:tcPr")
                            && !matches!(x.as_str(), "<w:p/>" | "<w:p></w:p>")
                        {
                            content += &x
                        }
                    }
                }
            }
            leading.continuations.clear();
            leading.bottom = bottom;
            leading.right = right;
            leading.xml = format!(
                "{}{content}</w:tc>",
                leading.xml.trim_end_matches("</w:tc>")
            );
            rects.retain(|r| !intersects(r));
            rects.push(leading);
        } else if kind == "split" {
            let i = rects
                .iter()
                .position(|r| r.covers(top, left))
                .ok_or("split target missing")?;
            let r = rects[i].clone();
            for y in r.top..r.bottom {
                for x in r.left..r.right {
                    if (y, x) != (r.top, r.left) {
                        rects.push(Rectangle::blank(y, x, &widths, None, ctx)?)
                    }
                }
            }
            rects[i].bottom = r.top + 1;
            rects[i].right = r.left + 1;
            rects[i].continuations.clear();
        } else {
            return Err(format!("invalid table structure operation: {kind}"));
        }
    }
    grid.children.retain(|(n, _)| n != "w:gridCol");
    let columns = widths
        .iter()
        .map(|w| format!(r#"<w:gridCol w:w="{w}"/>"#))
        .collect::<String>();
    grid.children.insert(0, (String::new(), columns));
    replace_child(&mut table.children, "w:tblGrid", grid.join(), &["w:tr"]);
    table.children.retain(|(n, _)| n != "w:tr");
    rects.sort_by_key(|r| r.left);
    for (i, mut row) in rows.into_iter().enumerate() {
        for r in rects.iter().filter(|r| r.top <= i && i < r.bottom) {
            row.children
                .push(("w:tc".into(), r.materialize(i, &widths, ctx)?))
        }
        table.children.push(("w:tr".into(), row.join()))
    }
    Ok(table.join())
}
