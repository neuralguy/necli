use crate::core::{
    model_mapper::{json_dumps, value_text, truthy},
    models::primitives::JsonMap,
};
use chrono::{DateTime, Utc};
use regex::{Captures, Regex};
use serde_json::{json, Value};
use std::{collections::HashMap, sync::LazyLock};

const EMPTY: &str = r#"<p class="empty">—</p>"#;
const HTML: &str = include_str!("templates/report.html");
const CSS: &str = include_str!("static/report.css");
const JS: &str = include_str!("static/report.js");

pub fn escape(value: &str) -> String {
    value
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}
fn field(item: &JsonMap, name: &str) -> String {
    item.get(name).map(value_text).unwrap_or_default()
}
fn e(item: &JsonMap, name: &str) -> String {
    escape(&field(item, name))
}
fn has(item: &JsonMap, name: &str) -> bool {
    item.get(name).is_some_and(truthy)
}
fn array(value: Option<&Value>) -> impl Iterator<Item = &Value> {
    value.and_then(Value::as_array).into_iter().flatten()
}
fn entries<'a>(parent: &'a JsonMap, key: &str) -> impl Iterator<Item = &'a JsonMap> {
    array(parent.get(key)).filter_map(Value::as_object)
}
fn empty_or(value: String) -> String {
    if value.is_empty() {
        EMPTY.into()
    } else {
        value
    }
}
fn numeric(value: Option<&Value>) -> i64 {
    value
        .and_then(crate::core::models::usage::int_value)
        .unwrap_or_default()
}
pub fn bars(rows: impl IntoIterator<Item = (String, i64)>, color: &str) -> String {
    let normalized: Vec<_> = rows
        .into_iter()
        .filter(|(label, _)| !label.trim().is_empty())
        .collect();
    if normalized.is_empty() {
        return EMPTY.into();
    }
    let max = normalized
        .iter()
        .map(|(_, count)| *count)
        .max()
        .filter(|max| *max != 0)
        .unwrap_or(1);
    normalized.into_iter().map(|(label,count)|{
        let width=count as f64/max as f64*100.;
        format!(r#"<div class="bar-row"><div class="bar-label">{}</div><div class="bar-track"><div class="bar-fill" style="width:{width:.1}%;background:{color}"></div></div><div class="bar-value">{count}</div></div>"#,escape(&label))
    }).collect()
}
fn template(source: &str, values: &HashMap<&str, String>) -> Result<String, String> {
    static SUBSTITUTION: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"\$\$|\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)").unwrap()
    });
    let mut missing = None;
    let result = SUBSTITUTION
        .replace_all(source, |item: &Captures<'_>| {
            if &item[0] == "$$" {
                return "$".into();
            }
            let key = item.get(1).or_else(|| item.get(2)).unwrap().as_str();
            match values.get(key) {
                Some(value) => value.clone(),
                None => {
                    missing = Some(key.to_owned());
                    String::new()
                }
            }
        })
        .into_owned();
    if let Some(key) = missing {
        Err(format!("Missing report template value: {key}"))
    } else {
        Ok(result)
    }
}
fn safe_script(value: &Value) -> String {
    json_dumps(value, false)
        .replace('<', r"\u003c")
        .replace('\u{2028}', r"\u2028")
        .replace('\u{2029}', r"\u2029")
}
// Labels use json.dumps(label) with its default ASCII escape policy,
// while metrics use ensure_ascii=False. Encode non-BMP characters as pairs.
fn script_label(label: &str) -> String {
    use std::fmt::Write;
    let mut result = String::new();
    for unit in safe_script(&json!(label)).encode_utf16() {
        if unit < 0x7f {
            result.push(unit as u8 as char);
        } else {
            write!(&mut result, "\\u{unit:04x}").expect("write to String");
        }
    }
    result
}
fn timestamp(value: Option<&Value>) -> Option<DateTime<Utc>> {
    let raw = value?.as_f64()?;
    if raw == 0. || !raw.is_finite() {
        return None;
    }
    DateTime::from_timestamp(raw.floor() as i64, 0)
}

pub fn render_html(
    analysis: &JsonMap,
    metrics: &JsonMap,
    lang: &str,
    localize: &dyn Fn(&str, &JsonMap) -> Result<String, String>,
) -> Result<String, String> {
    let t = |key: &str, args: &JsonMap| localize(&format!("insights.{key}"), args);
    let label = |key: &str| t(key, &Default::default());
    let copy = label("copy")?;
    let copy_all = label("copy_all")?;
    let paste = label("paste_agent")?;
    let prompt = |item: &JsonMap| -> String {
        if !has(item, "prompt") {
            return String::new();
        }
        format!(
            r#"<div class="pattern-prompt"><div class="prompt-label">{paste}</div><code>{}</code><button class="copy-btn" onclick="copyText(this)">{copy}</button></div>"#,
            e(item, "prompt")
        )
    };
    let span = timestamp(metrics.get("first_ts"))
        .zip(timestamp(metrics.get("last_ts")))
        .map(|(first, last)| format!("{} → {}", first.format("%Y-%m-%d"), last.format("%Y-%m-%d")))
        .unwrap_or_default();

    let mut glance_html = String::new();
    if let Some(glance) = analysis.get("glance").and_then(Value::as_object) {
        for key in ["working", "hindering", "quick_wins", "ambitious"] {
            if has(glance, key) {
                glance_html.push_str(&format!(
                    r#"<div class="glance-section"><strong>{}:</strong> {}</div>"#,
                    label(&format!("glance.{key}"))?,
                    e(glance, key)
                ));
            }
        }
    }
    let areas_html=entries(analysis,"project_areas").map(|item|
        format!(r#"<div class="project-area"><div class="area-header"><span class="area-name">{}</span><span class="area-count">{}</span></div><div class="area-desc">{}</div></div>"#,e(item,"name"),e(item,"sessions"),e(item,"desc"))
    ).collect();
    let wins_html=entries(analysis,"big_wins").map(|item|
        format!(r#"<div class="big-win"><div class="big-win-title">{}</div><div class="big-win-desc">{}</div></div>"#,e(item,"title"),e(item,"desc"))
    ).collect();
    let friction_html=entries(analysis,"friction").map(|item|{
        let examples:String=array(item.get("examples")).map(value_text).filter(|text|!text.trim().is_empty())
            .map(|text|format!("<li>{}</li>",escape(&text))).collect();
        let examples_block=if examples.is_empty(){String::new()}else{format!(r#"<ul class="friction-examples">{examples}</ul>"#)};
        format!(r#"<div class="friction-category"><div class="friction-title">{}</div><div class="friction-desc">{}</div>{examples_block}</div>"#,e(item,"title"),e(item,"desc"))
    }).collect();
    let why_you = label("why_you")?;
    let features_html=entries(analysis,"features_to_try").map(|item|{
        let example=if has(item,"example"){
            format!(r#"<div class="feature-code"><code>{}</code><button class="copy-btn" onclick="copyText(this)">{copy}</button></div>"#,e(item,"example"))
        }else{String::new()};
        format!(r#"<div class="feature-card"><div class="feature-title">{}</div><div class="feature-oneliner">{}</div><div class="feature-why"><strong>{why_you}</strong> {}</div>{example}</div>"#,e(item,"title"),e(item,"oneliner"),e(item,"why"))
    }).collect();
    let patterns_html=entries(analysis,"usage_patterns").map(|item|
        format!(r#"<div class="pattern-card"><div class="pattern-title">{}</div><div class="pattern-summary">{}</div><div class="pattern-detail">{}</div>{}</div>"#,e(item,"title"),e(item,"summary"),e(item,"detail"),prompt(item))
    ).collect();
    let getting_started = label("getting_started")?;
    let horizon_html=entries(analysis,"horizon").map(|item|{
        let tip=if has(item,"tip"){
            format!(r#"<div class="horizon-tip"><strong>{getting_started}</strong> {}</div>"#,e(item,"tip"))
        }else{String::new()};
        format!(r#"<div class="horizon-card"><div class="horizon-title">{}</div><div class="horizon-possible">{}</div>{tip}{}</div>"#,e(item,"title"),e(item,"possible"),prompt(item))
    }).collect();
    let agents_items=array(analysis.get("agents_md")).enumerate().filter_map(|(index,value)|{
        let item=value.as_object()?;
        let text=e(item,"text");
        let why=if has(item,"why"){format!(r#"<div class="cmd-why">{}</div>"#,e(item,"why"))}else{String::new()};
        Some(format!(r#"<div class="agent-rule-item"><input type="checkbox" id="cmd-{index}" class="cmd-checkbox" checked data-text="{text}"><label for="cmd-{index}"><code class="cmd-code">{text}</code><button class="copy-btn" onclick="copyCmdItem({index})">{copy}</button></label>{why}</div>"#))
    }).collect();
    let fun_html=analysis.get("fun_ending").and_then(Value::as_object).filter(|item|has(item,"headline"))
        .map(|item|format!(r#"<div class="fun-ending"><div class="fun-headline">"{}"</div><div class="fun-detail">{}</div></div>"#,e(item,"headline"),e(item,"detail"))).unwrap_or_default();

    let analysis_bars = |key: &str, color: &str| {
        bars(
            entries(analysis, key).map(|item| {
                (
                    item.get("label")
                        .map(value_text)
                        .unwrap_or_else(|| "None".into()),
                    numeric(item.get("count")),
                )
            }),
            color,
        )
    };
    let assignment = |name: &str| match name {
        "Morning (6-12)" => Some("tod.morning"),
        "Afternoon (12-18)" => Some("tod.afternoon"),
        "Evening (18-24)" => Some("tod.evening"),
        "Night (0-6)" => Some("tod.night"),
        "Traceback" => Some("err.traceback"),
        "Command/File not found" => Some("err.cmd_not_found"),
        "Permission denied" => Some("err.permission"),
        "Not found" => Some("err.not_found"),
        "Other error" => Some("err.other"),
        _ => None,
    };
    let metric_bars = |key: &str, color: &str, translate: bool| -> Result<String, String> {
        let rows = array(metrics.get(key))
            .filter_map(Value::as_array)
            .filter_map(|pair| pair.first().zip(pair.get(1)))
            .map(|(name, count)| {
                let mut name = value_text(name);
                if translate {
                    if let Some(key) = assignment(&name) {
                        name = label(key)?;
                    }
                }
                Ok((name, numeric(Some(count))))
            })
            .collect::<Result<Vec<_>, String>>()?;
        Ok(bars(rows, color))
    };
    let script = template(
        JS,
        &HashMap::from([
            ("report_data", safe_script(&Value::Object(metrics.clone()))),
            ("js_copy", script_label(&copy)),
            ("js_copied", script_label(&label("copied")?)),
            ("js_copied_n", script_label(&label("copied_n")?)),
            ("js_copy_all", script_label(&copy_all)),
        ]),
    )?;
    let count = |key: &str| metrics.get(key).cloned().unwrap_or_else(|| json!(0));
    let overlap = t(
        "overlap.text",
        json!({"n":count("overlap_events")}).as_object().unwrap(),
    )?;
    let subtitle = t(
        "report.subtitle",
        json!({
            "messages":count("total_user"),"sessions":count("total_sessions"),"span":span,
            "time":Utc::now().format("%Y-%m-%d %H:%M UTC").to_string(),
        })
        .as_object()
        .unwrap(),
    )?;
    let mut replacements = HashMap::from([
        ("agents_items", empty_or(agents_items)),
        ("areas_html", empty_or(areas_html)),
        ("copy_all", copy_all),
        ("error_bars", metric_bars("error_kinds", "#dc2626", true)?),
        ("features_html", empty_or(features_html)),
        ("friction_html", empty_or(friction_html)),
        ("fun_html", fun_html),
        ("glance_html", empty_or(glance_html)),
        ("horizon_html", empty_or(horizon_html)),
        ("intents_bars", analysis_bars("intents", "#2563eb")),
        ("lang", escape(lang)),
        ("overlap_text", overlap),
        ("patterns_html", empty_or(patterns_html)),
        (
            "satisfaction_bars",
            analysis_bars("satisfaction", "#eab308"),
        ),
        ("script", script),
        ("session_bars", analysis_bars("session_types", "#8b5cf6")),
        ("styles", CSS.into()),
        ("subtitle", subtitle),
        (
            "time_of_day_bars",
            metric_bars("time_of_day", "#8b5cf6", true)?,
        ),
        ("title", label("title")?),
        ("tools_bars", metric_bars("top_tools", "#0891b2", false)?),
        ("wins_html", empty_or(wins_html)),
    ]);
    for key in [
        "total_user",
        "total_sessions",
        "total_tool_calls",
        "active_days",
        "msgs_per_day",
        "avg_session_size",
    ] {
        replacements.insert(key, escape(&value_text(&count(key))));
    }
    for (key, translation) in [
        ("agents_hint", "agents.hint"),
        ("chart_errors", "chart.errors"),
        ("chart_intents", "chart.intents"),
        ("chart_overlap", "chart.overlap"),
        ("chart_satisfaction", "chart.satisfaction"),
        ("chart_session_types", "chart.session_types"),
        ("chart_time_of_day", "chart.tod"),
        ("chart_tools", "chart.tools"),
        ("glance_title", "glance.title"),
        ("section_agents", "section.agents"),
        ("section_features", "section.features"),
        ("section_friction", "section.friction"),
        ("section_horizon", "section.horizon"),
        ("section_patterns", "section.patterns"),
        ("section_usage", "section.usage"),
        ("section_wins", "section.wins"),
        ("section_work", "section.work"),
        ("stat_active_days", "stat.active_days"),
        ("stat_messages", "stat.messages"),
        ("stat_msgs_per_day", "stat.msgs_per_day"),
        ("stat_msgs_per_session", "stat.msgs_per_session"),
        ("stat_sessions", "stat.sessions"),
        ("stat_tool_calls", "stat.tool_calls"),
    ] {
        replacements.insert(key, label(translation)?);
    }
    template(HTML, &replacements)
}

#[cfg(test)]
mod parity_tests {
    use super::*;
    #[test]
    fn report_payload_and_labels_match_distinct_json_escape_policies() {
        assert_eq!(
            safe_script(&json!({"модель":["<code>",1.25]})),
            r#"{"модель": ["\u003ccode>", 1.25]}"#
        );
        assert_eq!(script_label("я🦀"), r#""\u044f\ud83e\udd80""#);
    }
}
