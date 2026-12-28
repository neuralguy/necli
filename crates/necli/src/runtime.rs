use super::{
    bootstrap::process::{enable_windows_virtual_terminal, initialize_process},
    cli::{cli_with_input, parse_cli, CliComposition, Command},
    interfaces::headless::command::read_stdin_if_piped,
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
    let parsed = match parse_cli(&args) {
        Ok(parsed) => parsed,
        Err(message) => {
            if message.code == 0 {
                let _ = writeln!(io::stdout().lock(), "{}", message.text);
            } else {
                let _ = writeln!(io::stderr().lock(), "{}", message.text);
            }
            return message.code;
        }
    };
    let _bundle = match crate::bootstrap::resources::prepare_bundle() {
        Ok(bundle) => bundle,
        Err(error) => {
            eprintln!("Failed to prepare bundled resources: {error}");
            return 1;
        }
    };
    // The headless callback defers process setup until it has actual input.
    // Read the pipe once, before Tokio creates helper threads: changing
    // inherited process variables is only safe at the single-threaded entry.
    let piped_input = if let Command::Run(options) = &parsed.command {
        let has_prompt = options.prompt.iter().any(|s| !s.trim().is_empty());
        let input = read_stdin_if_piped(has_prompt);
        if input
            .as_ref()
            .is_ok_and(|s| has_prompt || !s.trim().is_empty())
        {
            initialize_process(false);
            enable_windows_virtual_terminal();
        }
        Some(input)
    } else {
        None
    };
    let runtime = match tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime,
        Err(error) => {
            eprintln!("Error: {error}");
            return 1;
        }
    };
    runtime.block_on(cli_with_input(
        parsed,
        composition,
        &argv0.to_string_lossy(),
        piped_input,
    ))
}
