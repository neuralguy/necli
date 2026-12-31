use super::{
    bootstrap::process::{enable_windows_virtual_terminal, initialize_process},
    cli::{cli, parse_cli, CliComposition, Command},
    interfaces::headless::command::RunCommandOutput,
};
use std::ffi::OsString;
use std::io::{self, Write};

/// Run the native command with production-owned dependencies.
pub fn main(composition: &dyn CliComposition) -> i32 {
    main_with_args(std::env::args_os(), composition)
}

/// Keep startup and platform behavior at the entry point; frontend work owns
/// its Tokio resources only after parsing and process initialization.
pub fn main_with_args<I>(arguments: I, composition: &dyn CliComposition) -> i32
where
    I: IntoIterator<Item = OsString>,
{
    let mut args = arguments.into_iter().collect::<Vec<_>>();
    let argv0 = std::env::var_os("NECLI_ORIGINAL_ARGV0")
        .or_else(|| args.first().cloned())
        .unwrap_or_else(|| "necli".into());
    std::env::remove_var("NECLI_ORIGINAL_ARGV0");
    if args.is_empty() {
        args.push(argv0.clone());
    } else {
        args[0] = argv0.clone();
    }
    let mut command_args = args[1..].iter();
    let frontend = match command_args.next().and_then(|s| s.to_str()) {
        Some("--") => command_args.next().and_then(|s| s.to_str()),
        name => name,
    };
    if !matches!(frontend, Some("run" | "tg")) {
        enable_windows_virtual_terminal();
    }
    // Click invokes the group callback after choosing a valid command and
    // before parsing its options. Top-level and headless help stay lightweight.
    let _startup = match frontend {
        Some("cli" | "serve") => Some(initialize_process(true)),
        Some("tg") => Some(initialize_process(false)),
        _ => None,
    };
    let mut parsed = match parse_cli(&args) {
        Ok(parsed) => parsed,
        Err(message) => {
            if message.json {
                return RunCommandOutput::failure(&message.text, true, message.code).write();
            }
            let result = if message.code == 0 {
                writeln!(io::stdout().lock(), "{}", message.text)
            } else {
                writeln!(io::stderr().lock(), "{}", message.text)
            };
            return if result.is_err() { 1 } else { message.code };
        }
    };
    let json_output = if let Command::Run(options) = &mut parsed.command {
        necli_runtime::process::ignore_proxy_environment();
        options.resolve_api_key();
        std::env::remove_var("NECLI_API_KEY");
        options.json_output || options.full_json
    } else {
        false
    };
    let _bundle = match crate::bootstrap::resources::prepare_bundle() {
        Ok(bundle) => bundle,
        Err(error) => {
            let message = format!("Failed to prepare bundled resources: {error}");
            return RunCommandOutput::failure(&message, json_output, 1).write();
        }
    };
    let runtime = match tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime,
        Err(error) => {
            return RunCommandOutput::failure(&error.to_string(), json_output, 1).write();
        }
    };
    runtime.block_on(cli(parsed, composition, &argv0.to_string_lossy()))
}
