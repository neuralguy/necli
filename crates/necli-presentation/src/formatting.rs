// Treat the four ASCII information separators as whitespace too.
pub fn is_extended_whitespace(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}
pub fn trim_whitespace(s: &str) -> &str {
    s.trim_matches(is_extended_whitespace)
}

/// Format a token count with a compact unit suffix.
pub fn format_tokens(tokens: i64) -> String {
    if tokens < 1_000 {
        return tokens.to_string();
    }
    if tokens < 1_000_000 {
        return format!("{:.1}K", tokens as f64 / 1_000.0);
    }
    format!("{:.2}M", tokens as f64 / 1_000_000.0)
}

/// Format a monetary cost to two decimal places
pub fn format_cost(cost: f64) -> String {
    if cost.is_nan() {
        "$nan".into()
    } else {
        format!("${cost:.2}")
    }
}

pub fn estimated_cost(cost: Option<f64>) -> String {
    match cost {
        None => "—".into(),
        Some(value) if value > 0. && value < 0.0001 => "<$0.0001".into(),
        Some(value) if value > 0. && value < 0.01 => format!("≈${value:.4}"),
        Some(value) => format!("≈{}", format_cost(value)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn thresholds() {
        assert_eq!(format_tokens(999), "999");
        assert_eq!(format_tokens(1_000), "1.0K");
        assert_eq!(format_tokens(1_000_000), "1.00M");
        assert_eq!(format_cost(0.0), "$0.00");
        assert_eq!(format_cost(0.000456), "$0.00");
        assert_eq!(format_cost(0.2345), "$0.23");
        assert_eq!(format_cost(0.479), "$0.48");
        assert_eq!(format_cost(1.0), "$1.00");
    }
}
