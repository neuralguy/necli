use crate::core::model_mapper::string_repr;
use clap::Args;
use futures::future::BoxFuture;
use std::{io, path::PathBuf};

#[derive(Args, Clone, Debug, PartialEq, Eq)]
pub struct TelegramOptions {
    #[arg(long, default_value = ".", value_parser = directory, help = "Workspace directory")]
    pub workdir: PathBuf,
}

fn directory(path: &str) -> Result<PathBuf, String> {
    let path_buf = PathBuf::from(if path.is_empty() { "." } else { path });
    match path_buf.canonicalize() {
        Ok(resolved) if resolved.is_dir() => Ok(resolved),
        Ok(_) => Err(format!("Directory {} is a file.", string_repr(path))),
        Err(e) if e.kind() == io::ErrorKind::PermissionDenied => {
            Err(format!("Directory {} is not readable.", string_repr(path)))
        }
        Err(_) => Err(format!("Directory {} does not exist.", string_repr(path))),
    }
}

pub struct DeferredTelegramInvocation<'a> {
    pub resolve: Box<dyn FnOnce() -> Result<(), String> + 'a>,
}

pub enum TelegramInvocation<'a> {
    Deferred(DeferredTelegramInvocation<'a>),
    Start(Box<dyn FnOnce(PathBuf) -> BoxFuture<'a, Result<(), String>> + 'a>),
}

/// Validate the workspace before entering the runtime.
pub async fn telegram_command(
    start: TelegramInvocation<'_>,
    options: TelegramOptions,
) -> Result<(), String> {
    if !options.workdir.is_dir() {
        return Err("Expected a directory".into());
    }
    match start {
        TelegramInvocation::Deferred(d) => (d.resolve)(),
        TelegramInvocation::Start(f) => f(options.workdir).await,
    }
}
