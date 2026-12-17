use clap::Args;
use std::{future::Future, pin::Pin};

#[derive(Args, Clone, Debug, Default, PartialEq, Eq)]
pub struct InteractiveOptions {
    #[arg(long, short)]
    pub model: Option<String>,
    #[arg(long, short)]
    pub workdir: Option<String>,
    #[arg(long, short)]
    pub resume: Option<String>,
    #[arg(
        long = "api",
        short = 'A',
        help = "API provider (e.g. openai, anthropic). Activates the selected provider on startup"
    )]
    pub api_provider: Option<String>,
}

pub type LaunchResult<'a> = Pin<Box<dyn Future<Output = Result<(), String>> + 'a>>;

/// Launch a terminal session with resources owned by composition.
pub trait InteractiveLauncher {
    fn launch(&self, options: InteractiveOptions, resume_command: String) -> LaunchResult<'_>;
}

pub struct InteractiveInvocation<'a> {
    pub launch: &'a dyn InteractiveLauncher,
}

/// Forward unchanged options through the async runtime owned by the entry point.
pub async fn interactive(
    invocation: InteractiveInvocation<'_>,
    options: InteractiveOptions,
    argv0: &str,
) -> Result<(), String> {
    #[cfg(unix)]
    let executable = shlex::try_quote(argv0)
        .unwrap_or_else(|_| "necli".into())
        .into_owned();
    #[cfg(windows)]
    let executable = if argv0
        .chars()
        .all(|c| c.is_alphanumeric() || matches!(c, '\\' | '/' | ':' | '_' | '.' | '-'))
    {
        argv0.to_owned()
    } else {
        format!("& '{}'", argv0.replace('\'', "''"))
    };
    #[cfg(not(any(unix, windows)))]
    let executable = argv0.to_owned();
    invocation
        .launch
        .launch(options, format!("{executable} cli --resume"))
        .await
}
