use serde_json::{Map, Value};

fn usage_field_float(value: &Value) -> Result<f64, &'static str> {
    match value {
        Value::Bool(v) => Ok(if *v { 1.0 } else { 0.0 }),
        Value::String(s) => s.trim().parse().map_err(|_| "invalid numeric value"),
        value => value.as_f64().ok_or("invalid numeric value"),
    }
}

fn format_reset_after(seconds: Option<f64>, weekly: bool) -> Result<String, &'static str> {
    let Some(seconds) = seconds else {
        return Ok(if weekly { "1w" } else { "5h" }.into());
    };
    if !seconds.is_finite() {
        return Err("invalid reset countdown");
    }
    let total = (seconds / 60.0).ceil().max(0.0) as u128;
    Ok(if weekly {
        format!(
            "{}:{:02}:{:02}d",
            total / 1440,
            total % 1440 / 60,
            total % 60
        )
    } else {
        format!("{}:{:02}h", total / 60, total % 60)
    })
}

fn trim_fraction(s: &str) -> &str {
    if s.contains('.') {
        s.trim_end_matches('0').trim_end_matches('.')
    } else {
        s
    }
}

/// Format numbers with six significant figures.
fn general_number(n: f64) -> String {
    if n.is_nan() {
        return "nan".into();
    }
    if !n.is_finite() || n == 0.0 {
        return if n == 0.0 && n.is_sign_negative() {
            "-0".into()
        } else {
            n.to_string()
        };
    }
    let scientific = format!("{n:.5e}");
    let (mantissa, exponent) = scientific.split_once('e').unwrap();
    let exponent: i32 = exponent.parse().unwrap();
    if !(-4..6).contains(&exponent) {
        let sign = if exponent < 0 { '-' } else { '+' };
        return format!(
            "{}e{sign}{:02}",
            trim_fraction(mantissa),
            exponent.unsigned_abs()
        );
    }
    let decimals = (5 - exponent) as usize;
    trim_fraction(&format!("{n:.decimals$}")).into()
}

pub fn format_provider_usage(usage: Option<&Map<String, Value>>) -> Result<String, &'static str> {
    let mut values = Vec::new();
    for (percentage, reset, weekly) in [
        (
            "five_hour_remaining_percent",
            "five_hour_reset_after_seconds",
            false,
        ),
        ("remaining_percent", "reset_after_seconds", true),
    ] {
        let get = |key| usage.and_then(|m| m.get(key)).filter(|v| !v.is_null());
        let label = format_reset_after(get(reset).map(usage_field_float).transpose()?, weekly)?;
        let p = get(percentage)
            .map(usage_field_float)
            .transpose()?
            .map_or_else(|| "—".into(), general_number);
        values.push(format!("{p}%-{label}"));
    }
    Ok(values.join("|"))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn usage_countdowns_and_fallbacks() {
        assert_eq!(format_provider_usage(None), Ok("—%-5h|—%-1w".into()));
        let usage = serde_json::json!({"five_hour_remaining_percent":72.125,"five_hour_reset_after_seconds":3601,"remaining_percent":20,"reset_after_seconds":86400});
        assert_eq!(
            format_provider_usage(usage.as_object()),
            Ok("72.125%-1:01h|20%-1:00:00d".into())
        );
    }
}
