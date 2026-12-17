use super::localization::plural;
use chrono::{DateTime, Datelike, Local, TimeZone};

fn local_datetime(ts: f64) -> Result<DateTime<Local>, &'static str> {
    if !ts.is_finite() || ts.abs() >= i64::MAX as f64 {
        return Err("timestamp out of range");
    }
    let secs = ts.floor() as i64;
    let millis = ((ts - secs as f64) * 1_000_000.0).round_ties_even() as u32;
    let (secs, micros) = (secs + i64::from(millis == 1_000_000), millis % 1_000_000);
    let date = Local
        .timestamp_opt(secs, micros * 1_000)
        .single()
        .ok_or("timestamp out of range")?;
    if !(1..=9999).contains(&date.year()) {
        return Err("timestamp out of range");
    }
    Ok(date)
}

pub fn format_local(ts: f64, short: bool) -> Result<String, &'static str> {
    Ok(local_datetime(ts)?
        .format(if short {
            "%m-%d %H:%M"
        } else {
            "%Y-%m-%d %H:%M:%S"
        })
        .to_string())
}

pub fn format_relative(ts: f64, language: &str) -> Result<String, &'static str> {
    let now = Local::now();
    format_relative_at(
        ts,
        now.timestamp() as f64 + (now.timestamp_subsec_nanos() as f64 / 1e9),
        language,
    )
}

pub fn format_relative_at(ts: f64, now: f64, language: &str) -> Result<String, &'static str> {
    let diff = now - ts;
    let diff = if diff < 0.0 { 0.0 } else { diff };
    if diff < 60.0 {
        return Ok("just now".into());
    }
    if diff < 3_600.0 {
        let minutes = (diff / 60.0).floor() as i128;
        return Ok(format!(
            "{minutes} {} ago",
            plural(minutes, &["minute", "minutes"], language)?
        ));
    }
    if diff < 86_400.0 {
        let hours = (diff / 3_600.0).floor() as i128;
        if hours == 1 {
            return Ok("an hour ago".into());
        }
        return Ok(format!(
            "{hours} {} ago",
            plural(hours, &["hour", "hours"], language)?
        ));
    }
    if diff < 86_400.0 * 7.0 {
        let days = (diff / 86_400.0).floor() as i128;
        if days == 1 {
            return Ok("yesterday".into());
        }
        return Ok(format!(
            "{days} {} ago",
            plural(days, &["day", "days"], language)?
        ));
    }
    let date = local_datetime(ts)?;
    Ok(date
        .format(if date.year() == local_datetime(now)?.year() {
            "%b %d"
        } else {
            "%b %d %Y"
        })
        .to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn thresholds() {
        let now = 1_760_000_000.0;
        assert_eq!(
            format_relative_at(now - 59.0, now, "en"),
            Ok("just now".into())
        );
        assert_eq!(
            format_relative_at(now - 60.0, now, "en"),
            Ok("1 minute ago".into())
        );
        assert_eq!(
            format_relative_at(now - 3_600.0, now, "en"),
            Ok("an hour ago".into())
        );
        assert_eq!(
            format_relative_at(now - 86_400.0, now, "en"),
            Ok("yesterday".into())
        );
    }
}
