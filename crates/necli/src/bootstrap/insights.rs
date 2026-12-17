use crate::{
    core::ports::settings::SettingsPort,
    infrastructure::persistence::insights_report::list_reports,
    interfaces::cli::commands::{
        definitions::contracts::CommandUi, menus::insights_reports::insights_reports_interactive,
    },
};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::Arc,
};

pub fn delete_saved_report(directory: &Path, path: &Path) -> Result<(), String> {
    let paths = list_reports(directory).map_err(|error| error.to_string())?;
    if !paths
        .iter()
        .any(|saved| saved.file_name() == path.file_name())
    {
        return Err("Not a saved insights report".into());
    }
    let canonical = fs::canonicalize(path).map_err(|error| error.to_string())?;
    let directory = fs::canonicalize(directory).map_err(|error| error.to_string())?;
    if canonical.parent() != Some(directory.as_path()) {
        return Err("Report path escapes the configured directory".into());
    }
    fs::remove_file(path).map_err(|error| error.to_string())
}

pub async fn bind_insights_reports_menu(
    directory: PathBuf,
    settings: Arc<dyn SettingsPort>,
    ui: Arc<dyn CommandUi>,
) -> Result<(), String> {
    insights_reports_interactive(
        || list_reports(&directory).map_err(|error| error.to_string()),
        |path| delete_saved_report(&directory, path),
        settings.as_ref(),
        ui.as_ref(),
    )
    .await
}

pub type AnalyzeInsights = Arc<
    dyn Fn(
            String,
            &'static serde_json::Value,
        ) -> futures::future::BoxFuture<'static, Result<String, String>>
        + Send
        + Sync,
>;

pub fn bind_insights_generation(
    sessions: crate::application::sessions::service::SessionService,
    analyze: AnalyzeInsights,
    report_directory: PathBuf,
    settings: Arc<dyn SettingsPort>,
) -> crate::interfaces::cli::commands::menus::insights::GenerateInsights {
    use crate::{
        application::insights::service::generate_insights,
        infrastructure::persistence::insights_report::write_report,
        interfaces::shared::{insights::renderer::render_html, localization::Localization},
        resources::prompts::insights::build_insights_prompt,
    };
    Arc::new(move |progress| {
        let (sessions, settings, directory, analyze) = (
            sessions.clone(),
            settings.clone(),
            report_directory.clone(),
            analyze.clone(),
        );
        Box::pin(async move {
            let language = Localization::new(settings.as_ref()).get_lang();
            generate_insights(
                sessions,
                build_insights_prompt,
                move |prompt, schema| analyze(prompt, schema),
                move |analysis, metrics, lang| {
                    let localization = Localization::new(settings.as_ref());
                    render_html(analysis, metrics, lang, &|key, args| {
                        localization.t(key, args)
                    })
                },
                move |html| {
                    let path =
                        write_report(&html, &directory).map_err(|error| error.to_string())?;
                    Ok(serde_json::json!(path))
                },
                &language,
                Some(progress.as_ref()),
            )
            .await
        })
    })
}
