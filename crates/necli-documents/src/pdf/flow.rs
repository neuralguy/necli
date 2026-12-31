use super::{
    create::{Item, Page},
    typeset::{self, merged, num, Fonts, Line},
};
use krilla::{
    destination::XyzDestination,
    geom::Point,
    outline::{Outline, OutlineNode},
};
use serde_json::{json, Value};

#[derive(Clone, PartialEq)]
pub(super) struct Heading {
    title: String,
    level: usize,
    page: usize,
    y: f32,
}
pub(super) fn outline(headings: &[Heading]) -> Outline {
    fn node(rest: &mut &[Heading]) -> OutlineNode {
        let h = &rest[0];
        *rest = &rest[1..];
        let mut item = OutlineNode::new(
            h.title.clone(),
            XyzDestination::new(h.page - 1, Point::from_xy(0., h.y)),
        );
        while rest.first().is_some_and(|c| c.level > h.level) {
            item.push_child(node(rest));
        }
        item
    }
    let mut outline = Outline::new();
    let mut rest = headings;
    while !rest.is_empty() {
        outline.push_child(node(&mut rest));
    }
    outline
}

struct Story<'a> {
    fonts: &'a mut Fonts,
    config: &'a Value,
    pages: Vec<Page>,
    headings: Vec<Heading>,
    total: usize,
    left: f32,
    top: f32,
    bottom: f32,
    width: f32,
    y: f32,
}
impl Story<'_> {
    fn next(&mut self) -> Result<(), String> {
        if self.pages.len() >= 2000 {
            return Err("Flow exceeds 2000 pages".into());
        }
        let page = Page::sheet(self.config, self.pages.len() + 1);
        self.pages.push(page);
        self.y = self.top;
        Ok(())
    }
    fn push(&mut self, item: Item) {
        self.pages.last_mut().unwrap().items.push(item)
    }
    fn fit(&mut self, h: f32) -> Result<(), String> {
        if h > self.bottom - self.top + 0.01 {
            return Err(format!(
                "Block requires {h:.1} pt, only {:.1} available on an empty page",
                self.bottom - self.top
            ));
        }
        if self.y + h > self.bottom + 0.01 {
            self.next()?
        }
        Ok(())
    }
    fn paragraph(&mut self, spec: &Value, role: &str, keep: f32) -> Result<(), String> {
        let level = num(spec, "level", 1.) as usize;
        let mut v = if role == "heading" {
            merged(
                &json!({"size":(26.-level as f32*2.).max(15.),"bold":true,"spaceBefore":8,"spaceAfter":8}),
                spec,
            )
        } else {
            spec.clone()
        };
        let width = num(&v, "width", self.width);
        if width > self.width {
            return Err("Paragraph wider than content area".into());
        }
        let mut lines = typeset::layout(self.fonts, &v, width, self.pages.len(), self.total)?;
        self.y += num(&v, "spaceBefore", 0.);
        let together = role == "heading" || v["keepTogether"] == true;
        let h = typeset::height(&lines);
        if together && h > self.bottom - self.top {
            return Err("Kept paragraph exceeds a page".into());
        }
        let need = if keep > 0. && h + keep <= self.bottom - self.top {
            h + keep
        } else if together {
            h
        } else {
            lines[0].height()
        };
        if self.y + need > self.bottom && self.y > self.top {
            self.next()?;
            lines = typeset::layout(self.fonts, &v, width, self.pages.len(), self.total)?;
        }
        if role == "heading" {
            let title = v["text"].as_str().map(str::to_owned).unwrap_or_else(|| {
                v["runs"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(|r| r["text"].as_str())
                    .collect()
            });
            self.headings.push(Heading {
                title,
                level,
                page: self.pages.len(),
                y: self.y,
            });
        }
        v["type"] = "text".into();
        v["role"] = role.into();
        v["x"] = self.left.into();
        v["width"] = width.into();
        v["top"] = true.into();
        v.as_object_mut().unwrap().remove("runs");
        let mut rest = lines.as_slice();
        while !rest.is_empty() {
            self.fit(rest[0].height())?;
            let mut n = 0;
            let mut next_y = self.y;
            for l in rest {
                if next_y + l.height() > self.bottom + 0.01 {
                    break;
                }
                n += 1;
                next_y += l.advance;
            }
            if n == 0 {
                return Err("Line cannot fit the page".into());
            }
            if n == 1 && rest.len() > 2 && self.y > self.top {
                self.next()?;
                continue;
            }
            if n > 2 && n + 1 == rest.len() {
                n -= 1;
            }
            let fragment = &rest[..n];
            v["y"] = self.y.into();
            let item = Item::text(v.clone(), fragment.to_vec());
            if role == "listBody" {
                let mut list = Item::group("list", vec![Item::group("listItem", vec![item])]);
                list.spec["ordered"] = v["ordered"].clone();
                self.push(list)
            } else {
                self.push(item)
            }
            self.y += typeset::height(fragment);
            rest = &rest[n..];
            if !rest.is_empty() {
                self.next()?
            }
        }
        self.y += num(&v, "spaceAfter", 6.);
        Ok(())
    }
    fn table(&mut self, v: &Value) -> Result<(), String> {
        struct Cell {
            col: usize,
            row: usize,
            end: usize,
            spec: Value,
            width: f32,
            lines: Vec<Line>,
            height: f32,
        }
        let rows = v["rows"].as_array().unwrap();
        let header = num(v, "headerRows", 1.) as usize;
        if header > rows.len() {
            return Err("Too many table header rows".into());
        }
        let cols = if let Some(cols) = v["columns"].as_array() {
            cols.iter()
                .map(|n| n.as_f64().unwrap() as f32)
                .collect::<Vec<_>>()
        } else {
            let n = rows[0]
                .as_array()
                .unwrap()
                .iter()
                .map(|c| num(c, "colSpan", 1.) as usize)
                .sum::<usize>();
            if n > 256 {
                return Err("Table exceeds 256 columns".into());
            }
            vec![self.width / n as f32; n]
        };
        let mut xs = vec![self.left];
        for w in &cols {
            xs.push(xs.last().unwrap() + w);
        }
        if xs[cols.len()] > self.width + self.left + 0.01 {
            return Err("Table wider than content area".into());
        }
        let pad = num(v, "padding", 4.);
        let mut heights = vec![0f32; rows.len()];
        let mut occupied = vec![0; cols.len()];
        let mut end: Vec<_> = (1..=rows.len()).collect();
        let mut cells = Vec::new();
        for (r, row) in rows.iter().enumerate() {
            let mut col = 0;
            let mut line = Vec::new();
            for value in row.as_array().unwrap() {
                while col < cols.len() && occupied[col] > r {
                    col += 1
                }
                let span = num(value, "colSpan", 1.) as usize;
                let bottom = r + num(value, "rowSpan", 1.) as usize;
                if bottom > rows.len()
                    || col + span > cols.len()
                    || occupied[col..col + span].iter().any(|&v| v > r)
                    || (r < header && bottom > header)
                {
                    return Err(format!("Invalid table span at row {}", r + 1));
                }
                occupied[col..col + span].fill(bottom);
                end[r] = end[r].max(bottom);
                let width = xs[col + span] - xs[col];
                let mut spec = merged(&json!({"size":10,"bold":r<header}), &v["cellStyle"]);
                if r < header {
                    spec = merged(&spec, &v["headerStyle"])
                }
                if value.is_object() {
                    spec = merged(&spec, value)
                } else {
                    spec["text"] = value.clone()
                }
                let lines = typeset::layout(
                    self.fonts,
                    &spec,
                    width - 2. * pad,
                    self.pages.len(),
                    self.total,
                )?;
                let h = typeset::height(&lines) + 2. * pad;
                if bottom == r + 1 {
                    heights[r] = heights[r].max(h)
                }
                line.push(Cell {
                    col,
                    row: r,
                    end: bottom,
                    spec,
                    width,
                    lines,
                    height: h,
                });
                col += span;
            }
            if occupied.iter().any(|&n| n <= r) {
                return Err(format!("Missing cells in table row {}", r + 1));
            }
            cells.push(line);
        }
        for cell in cells.iter().flatten() {
            let extra = cell.height - heights[cell.row..cell.end].iter().sum::<f32>();
            if extra > 0. {
                heights[cell.end - 1] += extra;
            }
        }
        let mut starts = vec![0.];
        for h in &heights {
            starts.push(starts.last().unwrap() + h);
        }
        let draw = |story: &mut Self, from: usize, to: usize, group: &mut Vec<Item>| {
            for r in from..to {
                let mut row = Vec::new();
                for c in &cells[r] {
                    let x = xs[c.col];
                    let y = story.y;
                    let h = starts[c.end] - starts[r];
                    let w = c.width;
                    let fill = c.spec["background"].as_str().unwrap_or(if r < header {
                        "E7EBF1"
                    } else {
                        "FFFFFF"
                    });
                    let border = v["border"].as_str().unwrap_or("8794A5");
                    let bg = Item::raw(
                        json!({"type":"rect","x":x,"y":y,"width":w,"height":h,"color":fill,"stroke":border,"thickness":0.6}),
                    );
                    let spec = merged(
                        &c.spec,
                        &json!({"type":"text","x":x+pad,"y":y+pad,"width":w-2.*pad,"height":h-2.*pad,"top":true}),
                    );
                    let mut cell = Item::group(
                        if r < header { "headerCell" } else { "cell" },
                        vec![bg, Item::text(spec, c.lines.clone())],
                    );
                    cell.spec["colSpan"] = c.spec["colSpan"].clone();
                    cell.spec["rowSpan"] = (c.end - r).into();
                    row.push(cell);
                }
                group.push(Item::group("row", row));
                story.y += heights[r];
            }
        };
        let mut group = Vec::new();
        let mut r = header;
        if r == rows.len() {
            self.fit(starts[r])?;
            draw(self, 0, r, &mut group);
        }
        while r < rows.len() {
            let mut stop = end[r];
            let mut i = r + 1;
            while i < stop {
                stop = stop.max(end[i]);
                i += 1;
            }
            let h = starts[stop] - starts[r];
            if !group.is_empty() && self.y + h > self.bottom + 0.01 {
                self.push(Item::group("table", std::mem::take(&mut group)));
                self.next()?;
            }
            if group.is_empty() {
                self.fit(starts[header] + h)?;
                draw(self, 0, header, &mut group);
            }
            draw(self, r, stop, &mut group);
            r = stop;
        }
        self.push(Item::group("table", group));
        self.y += num(v, "spaceAfter", 6.);
        Ok(())
    }
    fn chart(&mut self, v: &Value) -> Result<(), String> {
        let vals = v["values"].as_array().unwrap();
        let labels = v["labels"].as_array();
        if labels.is_some_and(|l| l.len() != vals.len()) {
            return Err("Chart labels and values must have the same length".into());
        }
        let h = num(v, "height", 160.);
        let w = self.width;
        self.fit(h)?;
        let step = w / vals.len() as f32;
        let max = vals
            .iter()
            .map(|n| n.as_f64().unwrap() as f32)
            .fold(0., f32::max)
            .max(f32::EPSILON);
        let mut items = Vec::new();
        let mut last = None::<(f32, f32)>;
        let color = v["color"].as_str().unwrap_or("2867B2");
        for (i, n) in vals.iter().enumerate() {
            let x = self.left + i as f32 * step;
            let mid = x + step * 0.5;
            let bar = (h - 38.) * (n.as_f64().unwrap() as f32 / max);
            let y = self.y + h - 20. - bar;
            if v["kind"] == "line" {
                if let Some((a, b)) = last {
                    items.push(Item::raw(json!({"type":"line","x":a,"y":b,"x2":mid,"y2":y,"thickness":2,"color":color})))
                }
                items.push(Item::raw(json!({"type":"ellipse","x":mid-2.,"y":y-2.,"width":4,"height":4,"color":color})));
                last = Some((mid, y));
            } else if bar > 0. {
                items.push(Item::raw(json!({"type":"rect","x":x+step*0.15,"y":y,"width":step*0.7,"height":bar,"color":color})));
            }
            for (top, text) in [
                (y - 15., n.to_string()),
                (
                    self.y + h - 17.,
                    labels.map_or_else(
                        || (i + 1).to_string(),
                        |l| l[i].as_str().unwrap().to_string(),
                    ),
                ),
            ] {
                items.push(Item::raw(json!({"type":"text","x":x,"y":top,"height":15,"size":9,"width":step,"align":"center","text":text})));
            }
        }
        let mut chart = Item::group("chart", items);
        chart.spec["alt"] = v["alt"].clone();
        self.push(chart);
        self.y += h + 6.;
        Ok(())
    }
}

pub(super) fn paginate(
    fonts: &mut Fonts,
    recipe: &Value,
    blocks: &[Value],
) -> Result<(Vec<Page>, Vec<Heading>), String> {
    let page = &recipe["pageSetup"];
    let template = Page::sheet(page, 1);
    let margin = |side: &str| num(&page["margins"], side, num(page, "margin", 48.));
    let (left, top, bottom, width) = (
        margin("left"),
        margin("top"),
        template.height - margin("bottom"),
        template.width - margin("left") - margin("right"),
    );
    if width <= 0. || bottom <= top {
        return Err("Margins leave no content area".into());
    }
    let mut prev = Vec::<Heading>::new();
    let mut total = 1;
    let styled = |v: &Value| -> Result<Value, String> {
        let Some(style) = v["style"].as_str() else {
            return Ok(v.clone());
        };
        let base = recipe["styles"]
            .get(style)
            .ok_or_else(|| format!("Unknown style {style}"))?;
        Ok(merged(base, v))
    };
    for _ in 0..5 {
        let mut story = Story {
            fonts: &mut *fonts,
            config: page,
            pages: vec![],
            headings: vec![],
            total,
            left,
            top,
            bottom,
            width,
            y: top,
        };
        story.next()?;
        for (idx, block) in blocks.iter().enumerate() {
            let v = styled(block)?;
            let kind = v["type"].as_str().unwrap_or_default();
            let keep = if (kind == "heading" && v["keepWithNext"] != false
                || v["keepWithNext"] == true)
                && idx + 1 < blocks.len()
            {
                let next = styled(&blocks[idx + 1])?;
                num(&v, "spaceAfter", 8.)
                    + num(&next, "spaceBefore", 0.)
                    + num(&next, "height", num(&next, "size", 12.) * 1.35)
            } else {
                0.
            };
            match kind {
                "page_break" => story.next()?,
                "heading" | "paragraph" => story.paragraph(&v, kind, keep)?,
                "list" => {
                    let mut base = v.clone();
                    base.as_object_mut().unwrap().remove("items");
                    for (i, value) in v["items"].as_array().unwrap().iter().enumerate() {
                        let marker = if v["ordered"] == true {
                            format!("{}.", i + 1)
                        } else {
                            "•".into()
                        };
                        let mut spec = base.clone();
                        spec["text"] = format!("{marker} {}", value.as_str().unwrap()).into();
                        story.paragraph(&spec, "listBody", 0.)?;
                    }
                }
                "toc" => {
                    for h in &prev {
                        story.paragraph(&json!({"text":format!("{}   {}",h.title,h.page),"target":h.page,"indent":(h.level-1)*12,"size":12,"color":"24558A"}),"paragraph",0.)?;
                    }
                }
                "table" => story.table(&v)?,
                "chart" => story.chart(&v)?,
                "formula" => {
                    let (item, h) = super::formula::compose(story.fonts, &v, width)?;
                    story.fit(h)?;
                    let mut item = item;
                    item.spec["x"] = left.into();
                    item.spec["y"] = story.y.into();
                    story.push(item);
                    story.y += h + 6.;
                }
                "image" => {
                    let h = num(&v, "height", 0.);
                    let w = num(&v, "width", width);
                    if w > width {
                        return Err("Image wider than content area".into());
                    }
                    story.fit(h)?;
                    let item = merged(
                        &v,
                        &json!({"x":left+(width-w)*0.5,"y":story.y,"width":w,"fit":v["fit"].as_str().unwrap_or("contain")}),
                    );
                    story.push(Item::raw(item));
                    story.y += h + num(&v, "spaceAfter", 6.);
                }
                _ => return Err(format!("Unsupported block {kind}")),
            }
        }
        let needs_toc = blocks.iter().any(|v| v["type"] == "toc");
        if (!needs_toc || prev == story.headings) && total == story.pages.len() {
            for p in &mut story.pages {
                for key in ["header", "footer"] {
                    if let Some(items) = page[key].as_array() {
                        p.items.extend(items.iter().cloned().map(Item::raw));
                    }
                }
                if page["pageNumbers"] == true {
                    p.items.push(Item::raw(json!({"type":"text","text":"{page} / {pages}","x":left,"y":p.height-margin("bottom")*0.5,"width":width,"align":"right","size":10})));
                }
            }
            return Ok((story.pages, story.headings));
        }
        prev = story.headings;
        total = story.pages.len();
    }
    Err("Page numbering or table of contents did not converge".into())
}
