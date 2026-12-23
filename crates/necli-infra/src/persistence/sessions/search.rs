use super::{
    _first_user_message_title, _read_archive, db, err, local_timestamp, map, recover_history, text,
    JsonSessionRepository,
};
use crate::core::models::session::{SessionSearchMatch, SessionSearchResult};
use chrono::{Local, NaiveDate, TimeZone};
use rusqlite::{params, Connection, TransactionBehavior};
use unicode_casefold::UnicodeCaseFold;

fn index_history(
    repo: &JsonSessionRepository,
    id: &str,
) -> Result<(i64, Vec<SessionSearchMatch>), String> {
    let directory = repo.root.join(id);
    let (data, events, revision) = _read_archive(&directory, true)?;
    if !data["messages"].is_array() {
        return Err("history must contain a messages array".into());
    }
    let data = recover_history(&events, data).map_err(err)?;
    let payloads = repo.payloads();
    let messages = super::arr(&data["messages"]);
    let title = _first_user_message_title(messages, text(&data["title"]));
    let mut rows = Vec::new();
    for raw in messages {
        let message = payloads.decode_message(id, map(raw)?)?;
        if !matches!(message.role.as_str(), "user" | "assistant") {
            continue;
        }
        if local_timestamp(message.timestamp).is_none() {
            return Err("timestamp out of range".into());
        }
        rows.push(SessionSearchMatch {
            session_id: id.into(),
            title: title.clone(),
            working_dir: text(&data["working_dir"]).into(),
            history_path: String::new(),
            snippet: message.content()?,
            message_id: message.id,
            role: message.role,
            timestamp: message.timestamp,
        });
    }
    Ok((revision, rows))
}

fn refresh(
    conn: &mut Connection,
    repo: &JsonSessionRepository,
    exclude: &str,
) -> rusqlite::Result<Vec<String>> {
    let ids = conn
        .prepare("SELECT id FROM sessions WHERE indexed!=revision AND id!=? ORDER BY id")?
        .query_map([exclude], |r| r.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let mut warnings = Vec::new();
    for id in ids {
        let (revision, rows) = match index_history(repo, &id) {
            Ok(value) => value,
            Err(e) => {
                warnings.push(format!(
                    "{}/history.json: {e}",
                    repo.root.join(id.as_str()).display()
                ));
                continue;
            }
        };
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if tx.execute(
            "UPDATE sessions SET indexed=?2 WHERE id=?1 AND revision=?2 AND indexed!=?2",
            params![id, revision],
        )? == 0
        {
            continue;
        }
        tx.execute("DELETE FROM messages WHERE session_id=?", [&id])?;
        {
            let mut statement = tx.prepare("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)")?;
            for row in rows {
                statement.execute(params![
                    id,
                    row.title,
                    row.working_dir,
                    row.message_id,
                    row.role,
                    row.timestamp,
                    row.snippet,
                    row.snippet.case_fold().collect::<String>()
                ])?;
            }
        }
        tx.commit()?;
    }
    Ok(warnings)
}

fn date_bound(date: NaiveDate, end: bool) -> Result<f64, String> {
    let local = if end {
        date.and_hms_micro_opt(23, 59, 59, 999999)
    } else {
        date.and_hms_opt(0, 0, 0)
    }
    .ok_or("invalid local date")?;
    let dt = Local
        .from_local_datetime(&local)
        .earliest()
        .ok_or("date out of range")?;
    Ok(dt.timestamp_micros() as f64 / 1e6)
}

pub(super) fn query(
    repo: &JsonSessionRepository,
    query: &str,
    exclude: &str,
    date_from: Option<NaiveDate>,
    date_to: Option<NaiveDate>,
    limit: i64,
    offset: i64,
) -> Result<SessionSearchResult, String> {
    let start = date_from.map(|date| date_bound(date, false)).transpose()?;
    let end = date_to.map(|date| date_bound(date, true)).transpose()?;
    if !repo.root.exists() {
        return Ok(SessionSearchResult::default());
    }
    let mut conn = db::open(&repo.root)?;
    let warnings = refresh(&mut conn, repo, exclude)
        .map_err(|e| format!("Session search index failed: {e}"))?;
    let mut stmt=conn.prepare(
        "SELECT session_id,title,working_dir,message_id,role,timestamp,content,instr(folded_content,?1)-1
         FROM messages JOIN sessions ON sessions.id=messages.session_id
         WHERE indexed=revision AND session_id!=?2 AND instr(folded_content,?1)>0
         AND (?3 IS NULL OR timestamp>=?3) AND (?4 IS NULL OR timestamp<=?4)
         ORDER BY timestamp DESC,session_id DESC,message_id DESC LIMIT ?5 OFFSET ?6"
    ).map_err(err)?;
    let mut matches = stmt
        .query_map(
            params![
                query.case_fold().collect::<String>(),
                exclude,
                start,
                end,
                limit.saturating_add(1),
                offset
            ],
            |r| {
                let session_id: String = r.get(0)?;
                Ok(SessionSearchMatch {
                    history_path: repo
                        .root
                        .join(&session_id)
                        .join("history.json")
                        .to_string_lossy()
                        .into_owned(),
                    session_id,
                    title: r.get(1)?,
                    working_dir: r.get(2)?,
                    message_id: r.get(3)?,
                    role: r.get(4)?,
                    timestamp: r.get(5)?,
                    snippet: _search_excerpt(&r.get::<_, String>(6)?, r.get(7)?),
                })
            },
        )
        .map_err(err)?
        .collect::<rusqlite::Result<Vec<_>>>()
        .map_err(err)?;
    let has_more = matches.len() as i64 > limit;
    let length = if limit < 0 {
        (matches.len() as i64 + limit).max(0)
    } else {
        limit
    };
    matches.truncate(usize::try_from(length).unwrap_or(usize::MAX));
    Ok(SessionSearchResult {
        matches,
        has_more,
        warnings,
    })
}

pub fn _search_excerpt(content: &str, position: usize) -> String {
    let mut folded = 0;
    let mut original = 0;
    for (index, c) in content.chars().enumerate() {
        folded += std::iter::once(c).case_fold().count();
        if folded > position {
            original = index;
            break;
        }
    }
    let start = original.saturating_sub(150);
    let mut remaining = content.chars().skip(start);
    let mut snippet = remaining.by_ref().take(600).collect::<String>();
    if start != 0 {
        snippet.insert(0, '…');
    }
    if remaining.next().is_some() {
        snippet.push('…');
    }
    snippet
}
