use std::io::{self, BufRead};
fn main() {
    for line in io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        if line.trim().is_empty() {
            continue;
        }
        let reply = std::panic::catch_unwind(|| {
            let cmd: serde_json::Value = serde_json::from_str(&line).map_err(|e| e.to_string())?;
            pptx_engine_rs::handle(&cmd)
        });
        let answer = match reply {
            Ok(Ok(Some(v))) => v,
            Ok(Ok(None)) => break,
            Ok(Err(e)) => serde_json::json!({"ok":false,"error":e}),
            Err(_) => serde_json::json!({"ok":false,"error":"internal PPTX engine error"}),
        };
        println!("{}", answer);
    }
}
