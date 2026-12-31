use necli_application::sessions::service::SharedSession;
use necli_presentation::{
    formatting::{format_cost, format_tokens},
    localization::Localization,
};
use necli_runtime::frontend::RuntimeServices;
use serde_json::{json, Value};

pub(super) fn summary(
    services: &RuntimeServices,
    session: &SharedSession,
    period: Option<i64>,
) -> Result<String, String> {
    let loc = Localization::new(services.settings.as_ref());
    let label = |key: &str| loc.t(&format!("stats.{key}"), &Default::default());
    let count =
        |key: &str, n: Value| loc.t(&format!("stats.{key}"), json!({"n":n}).as_object().unwrap());
    let mut lines = Vec::new();
    if period.is_none() {
        let mut model = services.runtime.model_label();
        let session = session.lock();
        if session
            .messages
            .iter()
            .any(|m| m.role == "user" && !m.synthetic)
        {
            if model.is_empty() {
                model = session.last_model().to_owned();
            }
            let title = if session.title.is_empty() {
                &session.id
            } else {
                &session.title
            };
            lines.push(format!("{}: {title} · {model}", label("overview_session")?));
            lines.push(format!(
                "{}: {} / {}",
                label("metric_context")?,
                format_tokens(session.context_tokens()?),
                format_tokens(services.model_stats.get_context_limit(&model))
            ));
            let usage =
                |key: &str, input, cache, output, cost: Option<f64>| -> Result<String, String> {
                    Ok(format!(
                        "{}: {} {} · {} {} · {} {} · {}",
                        label(key)?,
                        label("overview_input")?,
                        format_tokens(input - cache),
                        label("overview_cache")?,
                        format_tokens(cache),
                        label("col_output")?,
                        format_tokens(output),
                        cost.map(format_cost).unwrap_or_else(|| "—".into())
                    ))
                };
            let estimate = session.agent_cost_estimate()?;
            lines.push(usage(
                "metric_main",
                session.input_tokens()?,
                session.cache_read_tokens(),
                session.output_tokens(),
                estimate,
            )?);
            let subagent_cost = session.subagent_cost();
            if subagent_cost != 0.
                || session.subagent_input_tokens != 0
                || session.subagent_output_tokens != 0
                || session.subagent_cache_read_tokens != 0
            {
                lines.push(usage(
                    "metric_subagents",
                    session.subagent_input_tokens,
                    session.subagent_cache_read_tokens,
                    session.subagent_output_tokens,
                    Some(subagent_cost),
                )?);
            }
            let cost = if estimate.is_some() {
                format_cost(session.total_cost()?)
            } else {
                "—".into()
            };
            lines.push(format!("{}: {cost}\n", label("col_cost")?));
        }
    }
    let stats = Value::Object(services.sessions.get_statistics(period)?);
    lines.push(match period {
        Some(days) => count("last_n_days", days.into())?,
        None => label("overall")?,
    });
    if stats["total_sessions"].as_i64().unwrap_or_default() == 0 {
        lines.push(label("no_data")?);
        return Ok(lines.join("\n"));
    }
    let totals = |row: &Value, input: &str, output: &str, cost: &str| -> Result<String, String> {
        let tokens = row[input]
            .as_i64()
            .unwrap_or_default()
            .checked_add(row[output].as_i64().unwrap_or_default())
            .ok_or("statistics token count exceeds supported range")?;
        Ok(format!(
            "{} · {}",
            count("tokens_count", format_tokens(tokens).into())?,
            format_cost(row[cost].as_f64().unwrap_or_default())
        ))
    };
    lines.push(format!(
        "{} · {} · {}",
        count("count_session", stats["total_sessions"].clone())?,
        count("count_message", stats["total_messages"].clone())?,
        totals(
            &stats,
            "total_input_tokens",
            "total_output_tokens",
            "total_cost"
        )?
    ));
    for key in ["by_model", "subagents_by_model"] {
        if let Some(models) = stats[key].as_object().filter(|m| !m.is_empty()) {
            if key == "subagents_by_model" {
                lines.push(label("metric_subagents")?);
            }
            for (model, row) in models {
                lines.push(format!(
                    "{model}: {}",
                    totals(row, "input_tokens", "output_tokens", "cost")?
                ));
            }
        }
    }
    Ok(lines.join("\n"))
}
