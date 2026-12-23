use super::{
    metrics::collect_metrics,
    schema::{parse_analysis, ANALYSIS_SCHEMA},
    sessions::{build_transcript, load_all_sessions},
};
use crate::{application::sessions::service::SessionService, core::models::primitives::JsonMap};
use serde_json::{json, Value};
use std::{future::Future, sync::Arc};
use tokio::task::spawn_blocking;

pub async fn generate_insights<F: Future<Output = Result<String, String>>>(
    sessions: SessionService,
    build_prompt: impl FnOnce(&str, &JsonMap, &str) -> String,
    analyze: impl FnOnce(String, &'static Value) -> F,
    render: impl FnOnce(&JsonMap, &JsonMap, &str) -> Result<String, String> + Send + 'static,
    write: impl FnOnce(String) -> Result<Value, String> + Send + 'static,
    language: &str,
    on_progress: Option<&(dyn Fn(&str) + Send + Sync)>,
) -> Result<JsonMap, String> {
    let stage = |name: &str| {
        if let Some(progress) = on_progress {
            progress(name)
        }
    };
    stage("sessions");
    let loaded = Arc::new(
        spawn_blocking(move || load_all_sessions(&sessions))
            .await
            .map_err(|e| e.to_string())??,
    );
    if loaded.is_empty() {
        return Err("no sessions to analyze".into());
    }
    let copied = loaded.clone();
    let (metrics, transcript) = tokio::try_join!(
        spawn_blocking(move || collect_metrics(&loaded)),
        spawn_blocking(move || build_transcript(&copied))
    )
    .map_err(|e| e.to_string())?;
    let (metrics, transcript) = (metrics?, transcript?);
    let prompt = build_prompt(&transcript, &metrics, language);
    stage("metrics");
    stage("model");
    let analysis = parse_analysis(&analyze(prompt, &ANALYSIS_SCHEMA).await?)?;
    stage("render");
    let (a, m, lang) = (analysis.clone(), metrics.clone(), language.to_owned());
    let html = spawn_blocking(move || render(&a, &m, &lang))
        .await
        .map_err(|e| e.to_string())??;
    let path = spawn_blocking(move || write(html))
        .await
        .map_err(|e| e.to_string())??;
    Ok(
        json!({"report_path":path,"metrics":metrics,"analysis":analysis})
            .as_object()
            .unwrap()
            .clone(),
    )
}
