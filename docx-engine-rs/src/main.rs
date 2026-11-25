use std::io::{self, BufRead, Write};

fn main() {
    let stdin = io::stdin();
    let mut stdout = io::BufWriter::new(io::stdout().lock());

    for line in stdin.lock().lines() {
        let line = match line {
            Ok(line) => line,
            Err(err) => {
                eprintln!("stdin: {err}");
                break;
            }
        };

        if line.trim().is_empty() {
            continue;
        }

        let reply = std::panic::catch_unwind(|| {
            let cmd: serde_json::Value = serde_json::from_str(&line).map_err(|e| e.to_string())?;
            docx_engine_rs::handle(&cmd)
        });

        match reply {
            Ok(Ok(Some(value))) => {
                if writeln!(stdout, "{value}").is_err() || stdout.flush().is_err() {
                    break;
                }
            }
            Ok(Ok(None)) => break,
            Ok(Err(message)) => {
                let _ = writeln!(
                    stdout,
                    "{}",
                    serde_json::json!({"ok": false, "error": message})
                );
                let _ = stdout.flush();
            }
            Err(_) => {
                let _ = writeln!(
                    stdout,
                    "{}",
                    serde_json::json!({"ok": false, "error": "internal panic"})
                );
                let _ = stdout.flush();
            }
        }
    }
}
