use crate::archive::{REL_NS, XML_DECL};
use crate::xml::escape_text;
use serde_json::{json, Value};

fn spreadsheet_column(mut index: usize) -> String {
    let mut label = String::new();

    while index > 0 {
        let digit = (index - 1) % 26;
        label.insert(0, (b'A' + digit as u8) as char);
        index = (index - 1) / 26;
    }

    label
}

fn cache(values: &[Value], numeric: bool, reference: Option<&str>) -> String {
    let (root, cache_kind, format) = if numeric {
        ("numRef", "numCache", "<c:formatCode>General</c:formatCode>")
    } else {
        ("strRef", "strCache", "")
    };
    let formula = reference
        .map(|formula| format!("<c:f>{}</c:f>", escape_text(formula)))
        .unwrap_or_default();
    let mut result = format!(
        "<c:{root}>{formula}<c:{cache_kind}>{format}<c:ptCount val=\"{}\"/>",
        values.len()
    );

    for (index, value) in values.iter().enumerate() {
        let output = if numeric {
            value
                .as_f64()
                .filter(|n| n.is_finite())
                .map(|n| n.to_string())
        } else {
            Some(
                value
                    .as_str()
                    .map(ToOwned::to_owned)
                    .unwrap_or_else(|| value.to_string()),
            )
        };

        if let Some(output) = output {
            result.push_str(&format!(
                "<c:pt idx=\"{index}\"><c:v>{}</c:v></c:pt>",
                escape_text(&output)
            ));
        }
    }

    result.push_str(&format!("</c:{cache_kind}></c:{root}>"));
    result
}

pub fn build_chart(chart: &Value, workbook_rel: Option<&str>) -> Result<String, String> {
    let kind = chart["kind"].as_str().unwrap_or("line");

    if !matches!(kind, "line" | "bar" | "area" | "pie") {
        return Err(format!("unsupported chart kind: {kind}"));
    }

    let categories = chart["categories"]
        .as_array()
        .ok_or("chart.categories required")?;
    let series = chart["series"].as_array().ok_or("chart.series required")?;
    let mut content = String::new();
    let colors = ["4472C4", "ED7D31", "A5A5A5", "FFC000", "5B9BD5", "70AD47"];

    for (index, set) in series.iter().enumerate() {
        let name = set["name"]
            .as_str()
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| format!("Series {}", index + 1));
        let values = set["values"].as_array().cloned().unwrap_or_default();
        let mut values = values
            .into_iter()
            .take(categories.len())
            .collect::<Vec<_>>();
        values.resize(categories.len(), Value::Null);
        let color = colors[index % colors.len()];

        let col = spreadsheet_column(index + 1);
        let title_cell = format!("Sheet1!${col}$1");
        content.push_str(&format!("<c:ser><c:idx val=\"{index}\"/><c:order val=\"{index}\"/><c:tx>{}</c:tx><c:spPr><a:solidFill><a:srgbClr val=\"{color}\"/></a:solidFill></c:spPr>", cache(&[json!(name)], false, Some(&title_cell))));

        if kind == "pie" {
            for (j, value) in values.iter().enumerate() {
                if !value.is_null() {
                    let color = colors[j % colors.len()];
                    content.push_str(&format!("<c:dPt><c:idx val=\"{j}\"/><c:spPr><a:solidFill><a:srgbClr val=\"{color}\"/></a:solidFill></c:spPr></c:dPt>"));
                }
            }
        }

        let cat_range = format!("Sheet1!$A$2:$A${}", categories.len() + 1);
        let val_range = format!("Sheet1!${col}$2:${col}${}", categories.len() + 1);
        content.push_str(&format!(
            "<c:cat>{}</c:cat><c:val>{}</c:val></c:ser>",
            cache(categories, false, Some(&cat_range)),
            cache(&values, true, Some(&val_range))
        ));
    }

    let plot = if kind == "pie" {
        format!("<c:pieChart><c:varyColors val=\"1\"/>{content}<c:firstSliceAng val=\"0\"/></c:pieChart>")
    } else {
        let chart_xml = match kind {
            "bar" => format!("<c:barChart><c:barDir val=\"col\"/><c:grouping val=\"clustered\"/>{content}<c:axId val=\"111111111\"/><c:axId val=\"222222222\"/></c:barChart>"),
            "area" => format!("<c:areaChart><c:grouping val=\"standard\"/>{content}<c:axId val=\"111111111\"/><c:axId val=\"222222222\"/></c:areaChart>"),
            _ => format!("<c:lineChart><c:grouping val=\"standard\"/>{content}<c:marker val=\"1\"/><c:axId val=\"111111111\"/><c:axId val=\"222222222\"/></c:lineChart>")
        };
        let axes = "<c:catAx><c:axId val=\"111111111\"/><c:scaling><c:orientation val=\"minMax\"/></c:scaling><c:axPos val=\"b\"/><c:crossAx val=\"222222222\"/></c:catAx><c:valAx><c:axId val=\"222222222\"/><c:scaling><c:orientation val=\"minMax\"/></c:scaling><c:axPos val=\"l\"/><c:crossAx val=\"111111111\"/></c:valAx>";
        format!("{chart_xml}{axes}")
    };
    let title = chart["title"].as_str().filter(|s| !s.is_empty()).map(|value| format!("<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{}</a:t></a:r></a:p></c:rich></c:tx></c:title>", escape_text(value))).unwrap_or_default();

    let workbook = workbook_rel
        .map(|id| {
            format!(
                "<c:externalData r:id=\"{}\"><c:autoUpdate val=\"0\"/></c:externalData>",
                crate::xml::escape_attr(id)
            )
        })
        .unwrap_or_default();
    Ok(format!("{XML_DECL}<c:chartSpace xmlns:c=\"http://schemas.openxmlformats.org/drawingml/2006/chart\" xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\" xmlns:r=\"{REL_NS}\"><c:chart>{title}<c:plotArea><c:layout/>{plot}</c:plotArea><c:plotVisOnly val=\"1\"/></c:chart>{workbook}</c:chartSpace>"))
}

pub fn parse_chart(xml: &str, part_path: &str) -> Option<Value> {
    let doc = roxmltree::Document::parse(xml).ok()?;
    let root = doc.root_element();
    let plot = root.descendants().find(|n| {
        n.is_element()
            && matches!(
                n.tag_name().name(),
                "barChart"
                    | "lineChart"
                    | "pieChart"
                    | "areaChart"
                    | "bar3DChart"
                    | "line3DChart"
                    | "pie3DChart"
                    | "area3DChart"
            )
    })?;
    let kind = match plot.tag_name().name() {
        "barChart" | "bar3DChart" => "bar",
        "lineChart" | "line3DChart" => "line",
        "pieChart" | "pie3DChart" => "pie",
        _ => "area",
    };
    let title = root
        .descendants()
        .find(|n| n.is_element() && n.tag_name().name() == "title")
        .map(|node| {
            node.descendants()
                .filter(|n| n.is_element() && n.tag_name().name() == "t")
                .filter_map(|n| n.text())
                .collect::<Vec<_>>()
                .join("")
        });
    let mut categories = Vec::new();
    let mut series = Vec::new();

    for s in plot
        .children()
        .filter(|n| n.is_element() && n.tag_name().name() == "ser")
    {
        let mut values: Vec<Option<f64>> = Vec::new();
        let mut name = None;

        for node in s.children().filter(|n| n.is_element()) {
            match node.tag_name().name() {
                "tx" => {
                    name = node
                        .descendants()
                        .find(|n| n.is_element() && n.tag_name().name() == "v")
                        .and_then(|n| n.text())
                        .map(ToOwned::to_owned)
                }
                "cat" => {
                    if categories.is_empty() {
                        categories = node
                            .descendants()
                            .filter(|n| n.is_element() && n.tag_name().name() == "pt")
                            .map(|pt| {
                                pt.descendants()
                                    .find(|n| n.is_element() && n.tag_name().name() == "v")
                                    .and_then(|v| v.text())
                                    .unwrap_or("")
                                    .to_string()
                            })
                            .collect();
                    }
                }
                "val" => {
                    values = node
                        .descendants()
                        .filter(|n| n.is_element() && n.tag_name().name() == "pt")
                        .map(|pt| {
                            pt.descendants()
                                .find(|n| n.is_element() && n.tag_name().name() == "v")
                                .and_then(|v| v.text())
                                .and_then(|s| s.parse::<f64>().ok())
                        })
                        .collect();
                }
                _ => {}
            }
        }

        let mut data = json!({"values": values});

        if let Some(name) = name {
            data["name"] = json!(name);
        }

        series.push(data);
    }

    let mut data =
        json!({"partPath": part_path, "kind": kind, "categories": categories, "series": series});

    if let Some(title) = title {
        data["title"] = json!(title);
    }

    Some(data)
}
