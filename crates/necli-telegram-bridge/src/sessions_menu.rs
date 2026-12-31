use super::{
    bridge::TelegramBridge,
    input::{ask_value, AskOptions, InputAction},
    keyboards::{build_inline_keyboard, topic_link},
    menu_state::TelegramMenuState,
    status::queue_telegram_action,
    view_helpers::{clip, escape_html},
};
use crate::interfaces::shared::{formatting::format_tokens, time::format_local};
use chrono::{Local, NaiveDate, TimeZone};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use unicode_casefold::UnicodeCaseFold;
const PAGE_SIZE: usize = 8;
type Result<T = ()> = std::result::Result<T, String>;
fn generation() -> String {
    format!("{:016x}", rand::random::<u64>())
}
fn resolve(path: &Path) -> PathBuf {
    path.canonicalize()
        .or_else(|_| std::path::absolute(path))
        .unwrap_or_else(|_| path.into())
}
pub fn _session_page(
    state: &TelegramMenuState,
    page: usize,
    b: &TelegramBridge,
) -> Result<(String, Value)> {
    let mut d = state.data.lock();
    let prefix = format!("sessions:{}", d.session_generation);
    let mut rows = vec![vec![
        (
            b.t("tgm.sessions_search_title"),
            format!("{prefix}:title:0"),
        ),
        (b.t("tgm.sessions_search_date"), format!("{prefix}:date:0")),
    ]];
    let pinned = b
        .services
        .pinned
        .as_ref()
        .ok_or("Missing pinned sessions")?
        .get_pinned();
    let current_id = b.services.session()?.lock().id.clone();
    let query = d
        .session_title_query
        .as_str()
        .case_fold()
        .collect::<String>();
    let mut matching = d
        .session_entries
        .iter()
        .enumerate()
        .filter(|(_, e)| {
            e["title"]
                .as_str()
                .unwrap_or_default()
                .case_fold()
                .collect::<String>()
                .contains(&query)
                && d.session_date.is_none_or(|date| {
                    Local
                        .timestamp_opt(
                            e["updated_at"].as_f64().unwrap_or_default().floor() as i64,
                            0,
                        )
                        .single()
                        .is_some_and(|v| v.date_naive() == date)
                })
        })
        .collect::<Vec<_>>();
    matching.sort_by_key(|(_, entry)| !pinned.contains(entry["id"].as_str().unwrap_or_default()));
    let pages = matching.len().div_ceil(PAGE_SIZE).max(1);
    let page = page.min(pages - 1);
    let mut text = b.translate("tgm.sessions_page", json!({"page":page+1,"pages":pages}));
    if !d.session_title_query.is_empty() || d.session_date.is_some() {
        let mut filters = vec![];
        if !d.session_title_query.is_empty() {
            filters.push(d.session_title_query.clone())
        }
        if let Some(date) = d.session_date {
            filters.push(date.to_string())
        }
        text.push_str(&format!(
            "\n{}",
            escape_html(clip(&filters.join(" · "), 200))
        ));
        rows.push(vec![(
            b.t("tgm.sessions_clear"),
            format!("{prefix}:clear:0"),
        )])
    }
    if matching.is_empty() {
        text.push_str(&format!("\n{}", b.t("tgm.sessions_no_matches")))
    }
    for (index, entry) in matching.into_iter().skip(page * PAGE_SIZE).take(PAGE_SIZE) {
        let id = entry["id"].as_str().unwrap_or_default();
        let marker = if pinned.contains(id) { "📌" } else { "💬" };
        let mark = if id == current_id { " ✓" } else { "" };
        let title = clip(entry["title"].as_str().unwrap_or_default(), 56);
        rows.push(vec![(
            format!("{marker}{mark} {title}"),
            format!("{prefix}:open:{index}"),
        )])
    }
    let mut navigation = vec![];
    if page > 0 {
        navigation.push((b.t("tgm.prev"), format!("{prefix}:page:{}", page - 1)))
    }
    if page + 1 < pages {
        navigation.push((b.t("tgm.next"), format!("{prefix}:page:{}", page + 1)))
    }
    if !navigation.is_empty() {
        rows.push(navigation)
    }
    d.session_page = page;
    Ok((text, build_inline_keyboard(&rows)))
}
pub fn _session_statistics(id: &str, b: &TelegramBridge) -> Result<Option<String>> {
    let Some(s) = b.services.sessions()?.load(id)? else {
        return Ok(None);
    };
    let tokens =
        format_tokens(s.total_tokens()? + s.subagent_input_tokens + s.subagent_output_tokens);
    Ok(Some(b.translate("tgm.session_statistics",json!({"updated":format_local(s.updated_at,false)?,"turns":s.message_count(),"tokens":tokens,"cost":format!("{:.2}",s.total_cost()?)}))))
}
fn _session_details(
    state: &TelegramMenuState,
    index: usize,
    statistics: &str,
    b: &TelegramBridge,
) -> Result<(String, Value)> {
    let d = state.data.lock();
    let entry = d.session_entries.get(index).ok_or("Missing session")?;
    let id = entry["id"].as_str().ok_or("Missing session")?;
    let prefix = format!("sessions:{}", d.session_generation);
    let pin = if b
        .services
        .pinned
        .as_ref()
        .ok_or("Missing pinned sessions")?
        .get_pinned()
        .contains(id)
    {
        "tgm.session_unpin"
    } else {
        "tgm.session_pin"
    };
    let title = escape_html(clip(entry["title"].as_str().unwrap_or_default(), 200));
    let (key, thread) = if let Some(topics) = b.topics() {
        ("tgm.topic_open", topics.find(id)?)
    } else {
        ("tgm.session_continue", None)
    };
    let mut rows = vec![vec![
        (b.t(pin), format!("{prefix}:pin:{index}")),
        (b.t(key), format!("{prefix}:continue:{index}")),
    ]];
    if thread.is_some_and(|t| t != 0) {
        rows.push(vec![(
            b.t("tgm.topic_delete"),
            format!("{prefix}:delete:{index}"),
        )])
    }
    rows.push(vec![(
        b.t("tgm.back"),
        format!("{prefix}:page:{}", d.session_page),
    )]);
    Ok((
        format!("<b>{title}</b>\n\n{statistics}"),
        build_inline_keyboard(&rows),
    ))
}
pub async fn show_sessions(b: &TelegramBridge, state: &TelegramMenuState) -> Result {
    let generation = generation();
    {
        let mut d = state.data.lock();
        d.session_generation = generation.clone();
        d.session_entries.clear();
        d.session_title_query.clear();
        d.session_date = None
    }
    let sessions = b
        .services
        .sessions
        .clone()
        .ok_or("Missing session service")?;
    let saved = tokio::task::spawn_blocking(move || sessions.list_sessions(0, true))
        .await
        .map_err(|e| e.to_string())??;
    let workdir = resolve(&b.services.runtime()?.working_directory());
    let empty = {
        let mut d = state.data.lock();
        if d.session_generation != generation {
            return Ok(());
        }
        d.session_entries = saved
            .into_iter()
            .filter_map(|entry| {
                let cwd = entry.get("working_dir")?.as_str()?;
                if cwd.is_empty() || resolve(Path::new(cwd)) != workdir {
                    return None;
                }
                let id = entry.get("id")?.as_str()?;
                let title = entry
                    .get("title")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .unwrap_or(id);
                Some(
                    json!({"id":id,"title":title,"updated_at":entry.get("updated_at")})
                        .as_object()
                        .unwrap()
                        .clone(),
                )
            })
            .collect();
        d.session_entries.is_empty()
    };
    if empty {
        b.say(&b.t("tgm.sessions_empty")).await;
        return Ok(());
    }
    let (text, keyboard) = _session_page(state, 0, b)?;
    b.send_immediate(&text, keyboard, true).await?;
    Ok(())
}
async fn _search_sessions(
    action: &str,
    gen: &str,
    b: &TelegramBridge,
    state: &TelegramMenuState,
) -> Result {
    while state.data.lock().session_generation == gen {
        let value = ask_value(
            &b.t(&format!("tgm.sessions_{action}_prompt")),
            b,
            state,
            &b.localization(),
            AskOptions::default(),
        )
        .await?
        .and_then(InputAction::text);
        let Some(value) =
            value.filter(|v| !v.is_empty() && state.data.lock().session_generation == gen)
        else {
            return Ok(());
        };
        if action == "title" {
            state.data.lock().session_title_query = value
        } else {
            let Some(date) = NaiveDate::parse_from_str(&value, "%Y-%m-%d")
                .ok()
                .filter(|date| date.to_string() == value)
            else {
                b.say(&b.t("tgm.sessions_date_invalid")).await;
                continue;
            };
            state.data.lock().session_date = Some(date)
        }
        state.data.lock().session_generation = generation();
        let (text, keyboard) = _session_page(state, 0, b)?;
        b.send_immediate(&text, keyboard, true).await?;
        return Ok(());
    }
    Ok(())
}
fn clear(state: &TelegramMenuState) {
    let mut d = state.data.lock();
    d.session_generation.clear();
    d.session_entries.clear()
}
async fn stale(b: &TelegramBridge, cb: &Value) -> Result {
    b.answer_callback(cb, &b.t("tgm.stale_menu"), true).await;
    Ok(())
}
pub async fn handle_session_callback(
    data: &str,
    cb: &Value,
    b: &TelegramBridge,
    state: &TelegramMenuState,
) -> Result {
    let parts = data.split(':').collect::<Vec<_>>();
    let [_, gen, action, number] = parts.as_slice() else {
        return stale(b, cb).await;
    };
    let (gen, action, number) = (*gen, *action, *number);
    if gen.is_empty()
        || gen != state.data.lock().session_generation
        || !number.bytes().all(|n| n.is_ascii_digit())
    {
        return stale(b, cb).await;
    }
    let Ok(index) = number.parse::<usize>() else {
        return stale(b, cb).await;
    };
    if matches!(action, "title" | "date") {
        let (action, gen, bridge, menu) = (
            action.to_string(),
            gen.to_string(),
            b.clone(),
            state.clone(),
        );
        state.spawn(async move { _search_sessions(&action, &gen, &bridge, &menu).await })?;
        b.answer_callback(cb, "", false).await;
        return Ok(());
    }
    let (text, keyboard) = if matches!(action, "page" | "clear") {
        if action == "clear" {
            let mut d = state.data.lock();
            d.session_title_query.clear();
            d.session_date = None
        }
        _session_page(state, index, b)?
    } else {
        let item = state.data.lock().session_entries.get(index).cloned();
        let Some(entry) = item else {
            return stale(b, cb).await;
        };
        let id = entry["id"].as_str().unwrap_or_default();
        let title = entry["title"].as_str().unwrap_or_default();
        let topics = b.topics();
        match action {
            "delete" | "remove" => {
                let Some(topics) = topics else {
                    return stale(b, cb).await;
                };
                let Some(thread) = topics.find(id)?.filter(|t| *t != 0) else {
                    return stale(b, cb).await;
                };
                let message = cb["message"]["message_id"]
                    .as_i64()
                    .ok_or("Missing message")?;
                let proof = (gen.to_string(), id.to_string(), thread, message);
                if action == "remove" {
                    if state.data.lock().topic_confirmation.as_ref() != Some(&proof) {
                        return stale(b, cb).await;
                    }
                    let hooks = b.hooks.lock().clone();
                    let busy = || hooks.topic_busy.as_ref().is_none_or(|check| check());
                    if busy() {
                        b.answer_callback(cb, &b.t("tgm.topic_busy"), true).await;
                        return Ok(());
                    }
                    state.data.lock().topic_confirmation = None;
                    if topics
                        .delete(id, thread, busy, hooks.reset_active_topic)
                        .await?
                    {
                        b.answer_callback(cb, "", false).await;
                        clear(state);
                        if topics.thread() != thread {
                            b.edit_inline_message(cb, &b.t("tgm.topic_deleted"), Value::Null)
                                .await
                        }
                    } else {
                        b.answer_callback(cb, &b.t("tgm.topic_busy"), true).await
                    }
                    return Ok(());
                }
                state.data.lock().topic_confirmation = Some(proof);
                (
                    b.translate(
                        "tgm.topic_confirm",
                        json!({"title":escape_html(clip(title,200))}),
                    ),
                    build_inline_keyboard(&[vec![
                        (
                            b.t("tgm.topic_delete"),
                            format!("sessions:{gen}:remove:{index}"),
                        ),
                        (b.t("tgm.back"), format!("sessions:{gen}:open:{index}")),
                    ]]),
                )
            }
            "continue" => {
                if let Some(topics) = topics {
                    b.answer_callback(cb, "", false).await;
                    let url = topics.open(title, Some(id)).await?;
                    b.edit_inline_message(
                        cb,
                        &escape_html(clip(title, 200)),
                        topic_link(&url, &b.localization()),
                    )
                    .await;
                    return Ok(());
                }
                queue_telegram_action(&format!("switch_session:{id}"), None, b)?;
                clear(state);
                (b.t("tgm.session_selected"), Value::Null)
            }
            "pin" | "open" => {
                let bridge = b.clone();
                let lookup = id.to_string();
                let stats =
                    tokio::task::spawn_blocking(move || _session_statistics(&lookup, &bridge))
                        .await
                        .map_err(|e| e.to_string())??;
                let Some(stats) = stats.filter(|_| state.data.lock().session_generation == gen)
                else {
                    return stale(b, cb).await;
                };
                if action == "pin" {
                    b.services
                        .pinned
                        .as_ref()
                        .ok_or("Missing pinned sessions")?
                        .toggle(id)?;
                }
                state.data.lock().topic_confirmation = None;
                _session_details(state, index, &stats, b)?
            }
            _ => return stale(b, cb).await,
        }
    };
    b.answer_callback(cb, "", false).await;
    b.edit_inline_message(cb, &text, keyboard).await;
    Ok(())
}
