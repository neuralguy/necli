use super::interfaces::{
    cli::commands::interactive::InteractiveOptions,
    headless::{command::RunOptions, server::ServeOptions},
    telegram::command::TelegramOptions,
};
use clap::{Parser, Subcommand};

#[derive(Parser, Clone, Debug)]
#[command(
    name = "necli",
    about = "Run the AI coding agent",
    disable_help_subcommand = true,
    arg_required_else_help = true
)]
pub struct Cli {
    #[command(subcommand)]
    pub command: Command,
}

#[derive(Subcommand, Clone, Debug)]
pub enum Command {
    /// Interactive terminal chat
    Cli(InteractiveOptions),
    /// Headless one-shot and continuous integration mode
    Run(RunOptions),
    /// HTTP API server with JSON and SSE responses
    Serve(ServeOptions),
    /// Run Telegram without the terminal UI
    Tg(TelegramOptions),
}

use crate::core::model_mapper::string_repr;
use clap::{error::ContextKind, CommandFactory};
use indexmap::IndexMap;
use std::{error::Error, ffi::OsString, path::Path};

/// Click uses stdout for explicit help and stderr for usage errors, including
/// the root group's implicit help when no command was supplied.
#[derive(Debug)]
pub(crate) struct CliMessage {
    pub json: bool,
    pub code: i32,
    pub text: String,
}

impl CliMessage {
    fn error(text: String) -> Self {
        Self {
            json: false,
            code: 2,
            text: format!("Error: {text}"),
        }
    }
}

fn display_columns() -> usize {
    std::env::var("COLUMNS")
        .ok()
        .and_then(|v| v.parse().ok())
        .filter(|&n| n > 0)
        .or_else(|| {
            crossterm::terminal::size()
                .ok()
                .map(|(w, _)| w as usize)
                .filter(|&w| w > 0)
        })
        .unwrap_or(80)
}

/// All declarations are plain ASCII. Retain the double space before an
/// option's annotations, except where that space falls on a line break.
fn wrap(text: &str, width: usize, indent: usize) -> String {
    let mut result = String::new();
    let mut used = 0;
    let mut spaces = 0;
    for word in text.split(' ') {
        if !word.is_empty() {
            for part in word.split_inclusive('-') {
                if used > 0 && used + spaces + part.len() > width {
                    result.push('\n');
                    result.push_str(&" ".repeat(indent));
                    used = 0;
                }
                if used > 0 {
                    result.push_str(&" ".repeat(spaces));
                    used += spaces;
                }
                result.push_str(part);
                used += part.len();
                spaces = 0;
            }
        }
        spaces += 1;
    }
    result
}

fn definitions(rows: Vec<(String, String)>, width: usize) -> String {
    let column = rows
        .iter()
        .map(|(label, _)| label.len())
        .max()
        .unwrap_or(0)
        .min(30)
        + 2;
    let mut output = String::new();
    for (label, help) in rows {
        output.push_str("\n  ");
        output.push_str(&label);
        if help.is_empty() {
            continue;
        }
        if label.len() > column - 2 {
            output.push('\n');
            output.push_str(&" ".repeat(column + 2));
        } else {
            output.push_str(&" ".repeat(column - label.len()));
        }
        output.push_str(&wrap(
            &help,
            width.saturating_sub(column + 2).max(10),
            column + 2,
        ));
    }
    output
}

fn option_help(frontend: &str, arg: &clap::Arg) -> Option<(String, String)> {
    let name = arg.get_long()?;
    if name == "help" {
        return None;
    }
    let short = arg
        .get_short()
        .map_or_else(String::new, |c| format!("-{c}, "));
    let help = arg.get_help().map(|h| h.to_string()).unwrap_or_default();
    let choices = arg.get_possible_values();
    let (meta, notes) = match (frontend, name) {
        ("serve", "host") => (" TEXT".into(), "  [default: 127.0.0.1]"),
        ("serve", "port") => (" INTEGER RANGE".into(), "  [default: 8080; 0<=x<=65535]"),
        ("serve", "timeout") => (" FLOAT RANGE".into(), "  [default: 300; x>0]"),
        ("tg", "workdir") => (" DIRECTORY".into(), "  [default: .]"),
        ("serve", "workdir") => (" DIRECTORY".into(), ""),
        (_, "timeout") => (" FLOAT".into(), ""),
        (_, "max_tokens") => (" INTEGER RANGE".into(), "  [x>=0]"),
        _ if !choices.is_empty() => {
            let names = choices
                .iter()
                .map(|v| v.get_name())
                .collect::<Vec<_>>()
                .join("|");
            (
                format!(" [{names}]"),
                if name == "mode" {
                    "  [default: agent]"
                } else {
                    ""
                },
            )
        }
        _ if arg.get_action().takes_values() => (" TEXT".into(), ""),
        _ => (String::new(), ""),
    };
    Some((format!("{short}--{name}{meta}"), format!("{help}{notes}")))
}

// Match difflib.get_close_matches for the short, ASCII command and flag names.
// Ties in longest contiguous matches prefer the earliest left, then right run.
fn matching_chars(a: &[char], b: &[char]) -> usize {
    let mut best = (0, 0, 0);
    for i in 0..a.len() {
        for j in 0..b.len() {
            let n = a[i..]
                .iter()
                .zip(&b[j..])
                .take_while(|(l, r)| l == r)
                .count();
            if n > best.2 {
                best = (i, j, n);
            }
        }
    }
    let (i, j, n) = best;
    if n == 0 {
        return 0;
    }
    n + matching_chars(&a[..i], &b[..j]) + matching_chars(&a[i + n..], &b[j + n..])
}

fn suggestions(word: &str, candidates: impl Iterator<Item = String>) -> String {
    let word: Vec<_> = word.chars().collect();
    let mut scores = Vec::new();
    for name in candidates {
        let denom = name.len() + word.len();
        if 10 * name.len().min(word.len()) < 3 * denom {
            continue;
        }
        let matches = matching_chars(&name.chars().collect::<Vec<_>>(), &word);
        if 10 * matches >= 3 * denom {
            scores.push((matches, denom, name));
        }
    }
    scores.sort_by(|(x, a, left), (y, b, right)| (y * a).cmp(&(x * b)).then(right.cmp(left)));
    let mut choices: Vec<_> = scores
        .iter()
        .take(3)
        .map(|(_, _, name)| string_repr(name))
        .collect();
    choices.sort();
    match choices.len() {
        0 => String::new(),
        1 => format!(" Did you mean {}?", choices[0]),
        _ => format!(" (Did you mean one of: {}?)", choices.join(", ")),
    }
}

/// Presentation and token rules specific to the original Click entry point.
/// The option definitions and type conversions still come from the Rust
/// commands; no duplicate command registry or provider setup on help paths.
struct Click<'a> {
    cmd: &'a clap::Command,
    name: String,
}

impl Click<'_> {
    fn usage(&self) -> String {
        let args = match self.cmd.get_name() {
            "necli" => "[OPTIONS] COMMAND [ARGS]...",
            "run" => "[OPTIONS] [PROMPT]...",
            _ => "[OPTIONS]",
        };
        format!("Usage: {} {args}", self.name)
    }

    fn help(&self, columns: usize, code: i32) -> CliMessage {
        let width = columns.clamp(52, 80) - 2;
        let frontend = self.cmd.get_name();
        let about = match frontend {
            "cli" => "Forward unchanged command options to the composed launcher",
            "run" => "Run one prompt from arguments and redirected stdin. Reads until EOF.",
            "serve" => "Launch the composed HTTP server without consuming standard input",
            "tg" => "Run the Telegram frontend in the selected workspace",
            _ => "Run the AI coding agent",
        };
        let mut rows: Vec<_> = self
            .cmd
            .get_arguments()
            .filter_map(|arg| option_help(frontend, arg))
            .collect();
        rows.push(("--help".into(), "Show this message and exit.".into()));
        let mut text = format!(
            "{}\n\n  {}\n\nOptions:{}",
            self.usage(),
            wrap(about, width - 2, 2),
            definitions(rows, width)
        );
        if self.cmd.has_subcommands() {
            let mut rows: Vec<_> = self
                .cmd
                .get_subcommands()
                .map(|item| {
                    (
                        item.get_name().to_owned(),
                        item.get_about().map(|s| s.to_string()).unwrap_or_default(),
                    )
                })
                .collect();
            rows.sort();
            text.push_str("\n\nCommands:");
            text.push_str(&definitions(rows, width));
        }
        CliMessage {
            code,
            text,
            json: false,
        }
    }

    fn usage_error(&self, text: impl std::fmt::Display) -> CliMessage {
        CliMessage {
            json: false,
            code: 2,
            text: format!(
                "{}\nTry '{} --help' for help.\n\nError: {text}",
                self.usage(),
                self.name
            ),
        }
    }

    fn unknown(&self, name: &str) -> CliMessage {
        let hint = if name.starts_with("--") {
            suggestions(
                name,
                self.cmd
                    .get_arguments()
                    .filter_map(|a| a.get_long())
                    .map(|s| format!("--{s}")),
            )
        } else {
            String::new()
        };
        self.usage_error(format!("No such option {}.{hint}", string_repr(name)))
    }

    fn parse_error(&self, err: clap::Error) -> CliMessage {
        let context = |key| err.get(key).map(|s| s.to_string()).unwrap_or_default();
        let invalid = context(ContextKind::InvalidArg);
        let option = invalid.split_whitespace().next().unwrap_or_default();
        if let Some(arg) = self
            .cmd
            .get_arguments()
            .find(|arg| arg.get_long() == option.strip_prefix("--"))
        {
            let short = arg
                .get_short()
                .map_or_else(String::new, |c| format!(" / '-{c}'"));
            let choices = arg.get_possible_values();
            let reason = if !choices.is_empty() {
                let allowed = choices
                    .iter()
                    .map(|v| string_repr(v.get_name()))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!(
                    "{} is not one of {allowed}.",
                    string_repr(&context(ContextKind::InvalidValue))
                )
            } else {
                err.source()
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| "Invalid value.".into())
            };
            return self.usage_error(format!("Invalid value for '{option}'{short}: {reason}"));
        }
        self.usage_error(err.to_string().trim())
    }

    fn parse(&self, inputs: &[OsString]) -> Result<Cli, CliMessage> {
        let mut flags = IndexMap::<&str, Option<String>>::new();
        let mut words = Vec::new();
        let takes_prompt = self.cmd.get_name() == "run";
        let mut invalid = (takes_prompt && inputs.iter().any(|arg| arg.to_str().is_none()))
            .then(|| self.usage_error("run arguments must be valid UTF-8"));
        let mut args = inputs.iter().map(|s| s.to_string_lossy());
        while let Some(raw) = args.next() {
            if raw == "--" {
                words.extend(args.map(|x| x.into_owned()));
                break;
            }
            if !raw.starts_with('-') || raw == "-" {
                words.push(raw.into_owned());
                continue;
            }
            let long = raw.starts_with("--");
            let mut rest = &raw[1..];
            loop {
                let (spelling, tail) = if long {
                    let (key, value) = raw
                        .split_once('=')
                        .map_or((raw.as_ref(), None), |(k, v)| (k, Some(v)));
                    (key.to_owned(), value)
                } else {
                    let c = rest.chars().next().unwrap();
                    rest = &rest[c.len_utf8()..];
                    (format!("-{c}"), (!rest.is_empty()).then_some(rest))
                };
                let Some(arg) = self.cmd.get_arguments().find(|arg| {
                    if long {
                        arg.get_long() == spelling.strip_prefix("--")
                    } else {
                        arg.get_short() == spelling.chars().nth(1) && arg.get_long() != Some("help")
                    }
                }) else {
                    invalid.get_or_insert_with(|| self.unknown(&spelling));
                    break;
                };
                let key = arg.get_long().expect("public options have a long name");
                if arg.get_action().takes_values() {
                    let Some(value) = tail
                        .map(str::to_owned)
                        .or_else(|| args.next().map(|s| s.into_owned()))
                    else {
                        invalid.get_or_insert_with(|| {
                            CliMessage::error(format!("Option '{spelling}' requires an argument."))
                        });
                        break;
                    };
                    flags.insert(key, Some(value));
                    break;
                }
                if long && tail.is_some() {
                    invalid.get_or_insert_with(|| {
                        CliMessage::error(format!("Option '{spelling}' does not take a value."))
                    });
                    break;
                }
                flags.insert(key, None);
                if tail.is_none() {
                    break;
                }
            }
        }
        let failure = |mut message: CliMessage| {
            message.json =
                takes_prompt && (flags.contains_key("json") || flags.contains_key("full-json"));
            message
        };
        if let Some(message) = invalid {
            return Err(failure(message));
        }
        if flags.contains_key("help") {
            return Err(self.help(display_columns(), 0));
        }
        let mut argv = vec!["necli".to_owned(), self.cmd.get_name().to_owned()];
        argv.extend(flags.iter().map(|(key, value)| match value {
            Some(val) => format!("--{key}={val}"),
            None => format!("--{key}"),
        }));
        if takes_prompt && !words.is_empty() {
            argv.push("--".into());
            argv.append(&mut words);
        }
        let parsed = Cli::try_parse_from(argv)
            .map_err(|error| {
                if error.kind() == clap::error::ErrorKind::ArgumentConflict {
                    if flags.contains_key("full-json") && flags.contains_key("json") {
                        return self.usage_error("--json and --full-json are mutually exclusive");
                    }
                    if flags.contains_key("api") && flags.contains_key("base-url") {
                        return self.usage_error("--api and --base-url are mutually exclusive");
                    }
                }
                self.parse_error(error)
            })
            .map_err(failure)?;
        if !words.is_empty() {
            let plural = if words.len() == 1 { "" } else { "s" };
            return Err(self.usage_error(format!(
                "Got unexpected extra argument{plural} ({})",
                words.join(" ")
            )));
        }
        Ok(parsed)
    }
}

pub(crate) fn parse_cli(args: &[OsString]) -> Result<Cli, CliMessage> {
    let mut cmd = Cli::command();
    cmd.build();
    let name = Path::new(&args[0])
        .file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned();
    let root = Click { cmd: &cmd, name };
    if args.len() == 1 {
        return Err(root.help(display_columns(), 2));
    }
    let mut i = 1;
    let mut help = false;
    while let Some(token) = args.get(i) {
        let s = token.to_string_lossy();
        if s == "--" {
            i += 1;
            // Click resolves a command-looking option after the group
            // separator through the root parser once more. A second literal
            // separator remains the attempted command name.
            if !help && args.get(i).is_some_and(|arg| arg != "--") {
                continue;
            }
            break;
        }
        if !s.starts_with('-') || s == "-" {
            break;
        }
        if s == "--help" {
            help = true;
            i += 1;
            continue;
        }
        if s.starts_with("--help=") {
            return Err(CliMessage::error(
                "Option '--help' does not take a value.".into(),
            ));
        }
        let spelling = if s.starts_with("--") {
            s.split('=').next().unwrap().to_string()
        } else {
            s.chars().take(2).collect()
        };
        return Err(root.unknown(&spelling));
    }
    if help {
        return Err(root.help(display_columns(), 0));
    }
    let name = args
        .get(i)
        .ok_or_else(|| root.usage_error("Missing command."))?
        .to_string_lossy();
    let subcommand = cmd.find_subcommand(&*name).ok_or_else(|| {
        let hint = suggestions(&name, cmd.get_subcommands().map(|s| s.get_name().into()));
        root.usage_error(format!("No such command {}.{hint}", string_repr(&name)))
    })?;
    let frontend = Click {
        cmd: subcommand,
        name: format!("{} {name}", root.name),
    };
    let mut parsed = frontend.parse(&args[i + 1..])?;
    if let Command::Serve(options) = &mut parsed.command {
        options.validate().map_err(|s| frontend.usage_error(s))?;
    }
    Ok(parsed)
}

use super::interfaces::{
    cli::commands::interactive::{interactive, InteractiveInvocation, InteractiveLauncher},
    headless::{
        command::{run_with_input, HeadlessRun},
        server::{serve_command, ServeInvocation},
    },
    telegram::command::{telegram_command, TelegramInvocation},
};
use std::io::{self, Write};

/// These factories own invocation assembly, not CLI options and presentation.
pub trait CliComposition {
    fn terminal(&self) -> Result<Box<dyn InteractiveLauncher + '_>, String>;
    fn headless(&self, options: &RunOptions, key: &str) -> Result<Box<dyn HeadlessRun>, String>;
    fn serve(&self) -> Result<ServeInvocation<'_>, String>;
    fn telegram(&self) -> Result<TelegramInvocation<'_>, String>;
}

/// Forward parsed options unchanged to their respective command boundaries.
pub async fn cli(parsed: Cli, composition: &dyn CliComposition, argv0: &str) -> i32 {
    let result = match parsed.command {
        Command::Cli(options) => match composition.terminal() {
            Ok(launch) => {
                interactive(
                    InteractiveInvocation {
                        launch: launch.as_ref(),
                    },
                    options,
                    argv0,
                )
                .await
            }
            Err(error) => Err(error),
        },
        Command::Run(options) => {
            let mut progress_failed = false;
            let output = run_with_input(
                options,
                None,
                |options, key| composition.headless(options, key),
                &mut |line| {
                    if !progress_failed {
                        progress_failed = writeln!(io::stderr().lock(), "{line}").is_err();
                    }
                },
            )
            .await;
            let code = output.write();
            return if progress_failed && code == 0 {
                1
            } else {
                code
            };
        }
        Command::Serve(mut options) => {
            if let Err(error) = options.validate() {
                eprintln!("Error: {error}");
                return 2;
            }
            match composition.serve() {
                Ok(invocation) => serve_command(invocation, options).await,
                Err(error) => Err(error),
            }
        }
        Command::Tg(options) => match composition.telegram() {
            Ok(invocation) => telegram_command(invocation, options).await,
            Err(error) => Err(error),
        },
    };
    match result {
        Ok(()) => 0,
        Err(error) => {
            // Interactive model selection reports its own styled list on
            // stdout, then exits with failure and no extra ClickException.
            if !error.is_empty() {
                eprintln!("Error: {error}");
            }
            1
        }
    }
}


