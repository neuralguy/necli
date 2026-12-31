//! Route inline callbacks, checking snapshot identity before a destructive action.
use super::{
    agent_settings::show_agents,
    commands::{MenuResult, TelegramMenu},
    integration_settings::show_integrations,
    keyboards::{bot_commands, build_main_keyboard},
    menu_state::RouteTarget,
    model_settings::{show_autoprune, show_helpers},
    parameters::{show_language_settings, show_silent_settings},
    plugin_settings::show_plugins,
    sessions_menu::handle_session_callback,
    settings_panel::{run_settings_action, SettingsPanel},
    skill_settings::show_skills,
    status::{apply_mode, hard_stop, queue_telegram_action, show_mode, show_status},
    tool_settings::{show_permissions, show_tools},
    view_helpers::escape_html,
};
use crate::{
    core::ports::user_prompts::PromptAction,
    interfaces::shared::localization::{LANG_DISPLAY, SUPPORTED_LANGS},
};
use serde_json::{json, Value};

async fn _confirm_removal(
    m: &TelegramMenu,
    cb: &Value,
    kind: &str,
    target: String,
    identity: Value,
    text: Option<String>,
    label: Option<String>,
) -> MenuResult {
    let token = format!("{:016x}", rand::random::<u64>());
    m.state.data.lock().confirmation = Some((token.clone(), kind.into(), target, identity));
    m.show(
        Some(cb),
        &text.unwrap_or_else(|| m.t("tgm.confirm_removal")),
        &vec![vec![
            (
                label.unwrap_or_else(|| m.t("tgm.confirm_btn")),
                format!("confirm:yes:{token}"),
            ),
            (m.t("tgm.cancel_btn"), format!("confirm:no:{token}")),
        ]],
    )
    .await
}
async fn confirm(m: &TelegramMenu, cb: &Value, parts: &[&str]) -> MenuResult {
    let [_, answer @ ("yes" | "no"), token] = parts else {
        return m.stale(cb).await;
    };
    let pending = {
        let mut d = m.state.data.lock();
        if d.confirmation.as_ref().is_some_and(|p| p.0 == *token) {
            d.confirmation.take()
        } else {
            None
        }
    };
    let Some((_, kind, target, identity)) = pending else {
        return m.stale(cb).await;
    };
    let yes = *answer == "yes";
    match kind.as_str() {
        "router" => {
            if m.router(&target).map(Value::Object).as_ref() != Some(&identity) {
                return m.stale(cb).await;
            }
            if yes {
                m.delete_router(cb, &target).await
            } else {
                m.show_router_detail(Some(cb), &target).await
            }
        }
        "role" => {
            let prompts = m.user_prompts.list_user_prompts()?;
            let Some(index) = prompts.iter().position(|v| json!(v) == identity) else {
                return m.stale(cb).await;
            };
            if yes {
                if !m
                    .user_prompts
                    .apply_if_unchanged(&prompts[index], PromptAction::Delete)?
                {
                    return m.stale(cb).await;
                }
                m.show_role(Some(cb)).await
            } else {
                m.show_role_prompt(Some(cb), index).await
            }
        }
        _ => {
            let Some((id, i)) = target.rsplit_once(':') else {
                return m.stale(cb).await;
            };
            let index = index(i)?;
            if kind == "model" {
                let Some(p) = m.services.providers.get_provider(id) else {
                    return m.stale(cb).await;
                };
                if p.models.get(index).is_none_or(|v| json!(v) != identity) {
                    return m.stale(cb).await;
                }
                if yes {
                    m.delete_provider_model(cb, id, index).await
                } else {
                    m.show_provider_model_actions(Some(cb), id, index).await
                }
            } else {
                let credentials = m.services.providers.credentials(id);
                if credentials.get(index).is_none_or(|v| json!(v) != identity) {
                    return m.stale(cb).await;
                }
                m.key_action_flow(cb, id, index, if yes { "delete" } else { "menu" })
                    .await
            }
        }
    }
}
fn index(raw: &str) -> MenuResult<usize> {
    raw.parse().map_err(|_| format!("Invalid index: {raw}"))
}
fn page(raw: &str) -> MenuResult<i64> {
    raw.parse().map_err(|_| format!("Invalid page: {raw}"))
}

async fn input_flow(m: TelegramMenu, data: String, cb: Value) -> MenuResult {
    let cb = &cb;
    match data.split(':').collect::<Vec<_>>().as_slice() {
        ["poll", ..] => m.poll.handle_callback(&data, cb).await,
        ["mdlfilter"] => m.flow_model_filter(cb).await,
        ["rtrfilter"] => m.flow_router_filter(cb).await,
        ["rtradd"] => m.create_router_flow(cb).await,
        ["rtrtime", id] => m.router_timeout_flow(cb, id).await,
        ["rtrrounds", id] => m.router_round_settings_flow(cb, id, "rounds").await,
        ["rtrdelay", id] => {
            m.router_round_settings_flow(cb, id, "round_delay_seconds")
                .await
        }
        ["rtrmode", id] => m.select_router_mode(cb, id).await,
        ["rtrdecision", id] => m.router_decision_flow(cb, id).await,
        ["rtrhint", id] => m.router_guidance_flow(cb, id).await,
        ["rtren", id] => m.rename_router_flow(cb, id).await,
        ["prdadd"] => m.add_provider_flow(cb).await,
        ["prda", id, "edit"] => m.edit_provider_flow(cb, id).await,
        ["prda", id, "proxy"] => m.edit_oauth_proxy_flow(cb, id).await,
        ["prda", id, "delask"] => m.delete_provider_flow(cb, id).await,
        ["prkadd", id] => m.add_key_flow(cb, id).await,
        ["prka", id, i, action] => m.key_action_flow(cb, id, index(i)?, action).await,
        ["prmedit", id, i] => m.edit_provider_model_flow(cb, id, index(i)?).await,
        ["prmadd", id] => m.add_provider_model_flow(cb, id).await,
        ["par", "temp"] => m.flow_param_input(cb, "temperature").await,
        ["par", "tokens"] => m.flow_param_input(cb, "max_tokens").await,
        ["role", "create"] => m.create_role_flow(cb).await,
        ["role", "edit", i] => m.edit_role_flow(Some(cb), index(i)?).await,
        _ => m.stale(cb).await,
    }
}
async fn language(m: &TelegramMenu, cb: &Value, language: &str) -> MenuResult {
    if !SUPPORTED_LANGS.contains(&language) {
        return m.stale(cb).await;
    }
    let b = &m.bridge;
    if language == m.l().get_lang() {
        b.answer_callback(cb, "", false).await;
        return Ok(());
    }
    m.l().set_lang(language)?;
    b.answer_callback(cb, "", false).await;
    show_language_settings(cb, b).await;
    let threaded = b.topics().is_some();
    let name = LANG_DISPLAY
        .iter()
        .find(|(code, _)| *code == language)
        .map_or(language, |(_, name)| name);
    b.send_immediate(
        &m.tr("lang.changed", json!({"name":name})),
        build_main_keyboard(&m.l(), m.remote.is_some(), threaded),
        true,
    )
    .await?;
    b.set_bot_commands(&bot_commands(&m.l(), threaded)).await;
    Ok(())
}
async fn settings_action(m: &TelegramMenu, cb: &Value, data: &str) -> MenuResult {
    let a = {
        let mut d = m.state.data.lock();
        d.settings_actions.get(data).cloned().map(|action| {
            if d.settings_running.insert(data.into()) {
                Some(action)
            } else {
                None
            }
        })
    };
    match a {
        None => return m.stale(cb).await,
        Some(None) => {
            m.bridge
                .answer_callback(cb, &m.t("tgm.action_running"), false)
                .await
        }
        Some(Some(action)) => {
            m.state.spawn(run_settings_action(
                data.into(),
                action,
                cb.clone(),
                m.clone(),
            ))?;
            m.bridge.answer_callback(cb, "", false).await;
        }
    }
    Ok(())
}
pub async fn route_callback(m: &TelegramMenu, data: &str, cb: &Value) -> MenuResult {
    let b = &m.bridge;
    let message = cb["message"]["message_id"].as_i64();
    let parts = data.split(':').collect::<Vec<_>>();
    match parts.as_slice() {
        ["noop"] => return Ok(()),
        ["taskv", ..] => return b.navigate_task_preview(data, cb).await,
        ["status", "refresh"] => return show_status(b, &m.projection, message).await,
        ["status", "stats", section, page, days] => {
            return super::statistics::show(m, cb, section, page, days).await;
        }
        ["compress", "confirm" | "cancel"] => {
            let valid = {
                let mut d = m.state.data.lock();
                if message.is_some() && message == d.compression_prompt_id {
                    d.compression_prompt_id.take()
                } else {
                    None
                }
            };
            let Some(id) = valid else {
                return m.stale(cb).await;
            };
            b.answer_callback(cb, "", false).await;
            if data == "compress:confirm" {
                b.edit_message_text_by_id(id, &m.t("tgm.compress_started"), Value::Null, true)
                    .await;
                let action = b
                    .topics()
                    .map_or_else(|| "compress".into(), |t| format!("compress:{}", t.thread()));
                queue_telegram_action(&action, Some(id), b)?;
            } else {
                b.delete_message(id).await;
            }
            return Ok(());
        }
        ["confirm", ..] => return confirm(m, cb, &parts).await,
        _ => (),
    }
    {
        let mut d = m.state.data.lock();
        d.confirmation = None;
        if data.starts_with("menu:") {
            d.settings_generation = d.settings_generation.wrapping_add(1);
            d.settings_actions = Default::default();
            if let Some(p) = d.pending.as_mut().filter(|p| !p.done()) {
                p.resolve(None);
            }
        }
    }
    let spawn = || -> MenuResult {
        m.state
            .spawn(input_flow(m.clone(), data.into(), cb.clone()))?;
        Ok(())
    };
    let panel = || SettingsPanel::new(m, cb);
    match parts.as_slice() {
        ["poll", ..]
        | ["rtrfilter" | "rtradd" | "prdadd"]
        | ["rtrtime" | "rtrrounds" | "rtrdelay" | "rtrmode" | "rtrdecision" | "rtrhint" | "rtren"
        | "prkadd" | "prmadd", _]
        | ["prda", _, "edit" | "proxy" | "delask"]
        | ["prka", _, _, "rename" | "proxy" | "balance" | "rpm"]
        | ["prmedit", _, _]
        | ["par", "temp" | "tokens"]
        | ["role", "create"]
        | ["role", "edit", _] => spawn(),
        ["sessions", ..] => handle_session_callback(data, cb, b, &m.state).await,
        ["cfginput", ..] => {
            let resolved = m
                .state
                .data
                .lock()
                .pending
                .as_mut()
                .filter(|p| !p.done())
                .is_some_and(|p| {
                    if let Some(value) = p.callbacks.get(data).cloned() {
                        p.resolve(value)
                    } else {
                        false
                    }
                });
            if !resolved {
                return m.stale(cb).await;
            }
            b.answer_callback(cb, "", false).await;
            Ok(())
        }
        ["cfg", ..] => settings_action(m, cb, data).await,
        ["menu", "helpers"] => show_helpers(panel()).await,
        ["menu", "autoprune"] => show_autoprune(panel()).await,
        ["menu", "tools"] => show_tools(panel(), 0).await,
        ["menu", "permissions"] => show_permissions(panel(), 0).await,
        ["menu", "skills"] => show_skills(panel(), 0).await,
        ["menu", "plugins"] => show_plugins(panel(), 0).await,
        ["menu", "agents"] => show_agents(panel()).await,
        ["menu", kind @ ("mcp" | "lsp")] => show_integrations(panel(), kind.to_string(), 0).await,
        ["menu", "settings" | "main"] => m.show_settings(cb).await,
        ["menu", "language"] => {
            show_language_settings(cb, b).await;
            Ok(())
        }
        ["language", lang] => language(m, cb, lang).await,
        ["settings", "silent"] | ["silent", "toggle" | "tools" | "answer"] => {
            if data == "silent:toggle" {
                b.set_silent_mode(!m.flag("telegram_silent_mode", false))
                    .await?;
            } else if data.starts_with("silent:") {
                b.set_silent_tool_dump(data == "silent:tools")?;
            }
            show_silent_settings(cb, b).await;
            Ok(())
        }
        ["menu", "models"] => {
            m.state.data.lock().route_pick_for = None;
            m.show_models(Some(cb), 0).await
        }
        ["mdl", n] => m.show_models(Some(cb), page(n)?).await,
        ["mdlfilter"] => {
            if m.state.data.lock().route_pick_for.is_none() {
                spawn()?;
            }
            Ok(())
        }
        ["mdlback"] => {
            let target = {
                let mut d = m.state.data.lock();
                d.model_generation.clear();
                d.route_pick_for.take()
            };
            if let Some(RouteTarget::Router(id)) = target {
                m.show_routes(cb, &id).await
            } else {
                m.show_routers(Some(cb), 0).await
            }
        }
        ["mdlsel", purpose, generation, n] => {
            let selected = {
                let mut d = m.state.data.lock();
                let route = d.route_pick_for.is_some();
                let good = if route { "r" } else { "m" };
                n.parse::<usize>()
                    .ok()
                    .filter(|i| {
                        *i < d.model_entries.len()
                            && n.bytes().all(|b| b.is_ascii_digit())
                            && *purpose == good
                            && *purpose == d.model_purpose
                            && *generation == d.model_generation
                    })
                    .map(|i| {
                        if route {
                            d.model_generation.clear();
                        }
                        (i, route)
                    })
            };
            match selected {
                None => m.stale(cb).await,
                Some((i, true)) => m.append_selected_route(cb, i).await,
                Some((i, false)) => m.select_model(cb, i).await,
            }
        }
        ["mdlsel", ..] | ["prmdel", ..] => m.stale(cb).await,
        ["menu", "routers"] => m.show_routers(Some(cb), 0).await,
        ["rtr", n] => m.show_routers(Some(cb), page(n)?).await,
        ["rtrsel", id] => m.show_router_detail(Some(cb), id).await,
        ["rttgl", id] => m.toggle_router(cb, id).await,
        ["rtrmove", id, i, offset] => m.move_route(cb, id, index(i)?, page(offset)?).await,
        ["rtrdel", id] => {
            let Some(r) = m.router(id) else {
                return m.stale(cb).await;
            };
            _confirm_removal(
                m,
                cb,
                "router",
                id.to_string(),
                Value::Object(r),
                None,
                None,
            )
            .await
        }
        ["rtroutes", id] => m.show_routes(cb, id).await,
        ["rtrm", id, i] => m.remove_route(cb, id, index(i)?).await,
        ["rtadd", id] => {
            m.add_route_pick(Some(cb), RouteTarget::Router(id.to_string()))
                .await
        }
        ["menu", "providers"] => m.show_providers(Some(cb), 0).await,
        ["prv", n] => m.show_providers(Some(cb), page(n)?).await,
        ["prdsel", id] => m.show_provider_detail(Some(cb), id).await,
        ["prda", id, "activate"] => m.activate_provider(cb, id).await,
        ["prda", id, "cache"] => m.toggle_prompt_cache(cb, id).await,
        ["prda", id, "streaming"] => m.toggle_streaming(cb, id).await,
        ["prda", _, _] => Ok(()),
        ["prka", id, i, "delete"] => {
            let i = index(i)?;
            if let Some(credential) = m.services.providers.credentials(id).get(i) {
                _confirm_removal(
                    m,
                    cb,
                    "credential",
                    format!("{id}:{i}"),
                    json!(credential),
                    None,
                    None,
                )
                .await?;
            }
            Ok(())
        }
        ["prka", id, i, a] => m.key_action_flow(cb, id, index(i)?, a).await,
        ["prk", id] => m.show_keys(Some(cb), id).await,
        ["prmdelask", id, i] => {
            let i = index(i)?;
            if let Some(model) = m
                .services
                .providers
                .get_provider(id)
                .and_then(|p| p.models.get(i).cloned())
            {
                _confirm_removal(
                    m,
                    cb,
                    "model",
                    format!("{id}:{i}"),
                    json!(model),
                    None,
                    None,
                )
                .await?;
            }
            Ok(())
        }
        ["prmsa", id, i] => m.show_provider_model_actions(Some(cb), id, index(i)?).await,
        ["prms", id] => m.show_provider_models(Some(cb), id, 0).await,
        ["prms", id, n] => m.show_provider_models(Some(cb), id, page(n)?).await,
        ["menu", "params" | "params_back"] => m.show_params(Some(cb)).await,
        ["par", mode @ ("pro" | "fast")] => {
            m.set(mode, !m.flag(mode, false))?;
            m.services.runtime.invalidate_model();
            m.show_params(Some(cb)).await
        }
        ["par", "effort"] => m.show_effort(cb).await,
        ["pareff", v] => m.set_effort(cb, if *v == "-" { "" } else { v }).await,
        ["menu", "role"] => m.show_role(Some(cb)).await,
        ["role", "toggle"] => m.toggle_role(cb).await,
        ["role", "view", i] => m.show_role_prompt(Some(cb), index(i)?).await,
        ["role", "select", i] => m.select_role_prompt(cb, index(i)?).await,
        ["role", "delete", i] => {
            let prompts = m.user_prompts.list_user_prompts()?;
            let Some(prompt) = prompts.get(index(i)?) else {
                return m.show_role(Some(cb)).await;
            };
            _confirm_removal(
                m,
                cb,
                "role",
                String::new(),
                json!(prompt),
                Some(escape_html(
                    m.tr("prompt.delete_q", json!({"name":prompt.name})),
                )),
                Some(format!("🗑 {}", m.t("api.delete"))),
            )
            .await
        }
        ["modeset", mode] => apply_mode(cb, mode, b).await,
        ["menu", "mode"] => show_mode(cb, b).await,
        ["stop", "hard", ..] => {
            let gen = b.state.lock().turn_generation;
            let allowed = data == format!("stop:hard:{gen}") && b.agent_busy() && {
                let mut d = m.state.data.lock();
                if d.stopped_generation == Some(gen) {
                    false
                } else {
                    d.stopped_generation = Some(gen);
                    true
                }
            };
            if !allowed {
                return m.stale(cb).await;
            }
            hard_stop(cb, b).await
        }
        _ => {
            b.answer_callback(cb, &m.t("tgm.stale_menu"), false).await;
            Ok(())
        }
    }
}
