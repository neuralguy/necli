use crate::{blocking, error, workspace::Workspace, Result};
use necli_core::ports::{
    background::{BackgroundManager, BackgroundProcessControl},
    events::NullEventSink,
};
use necli_infra::shell_process::shell_utf8_env;
use necli_tools::tools::runtime::background::BackgroundSupervisor;
use parking_lot::Mutex;
use portable_pty::{native_pty_system, ChildKiller, CommandBuilder, MasterPty, PtySize};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{Read, Write},
    sync::Arc,
};
use tauri::{ipc::Channel, State};

pub struct Processes {
    jobs: BackgroundSupervisor,
    terminals: Arc<Mutex<HashMap<String, Terminal>>>,
}

struct Terminal {
    master: Box<dyn MasterPty + Send>,
    input: Box<dyn Write + Send>,
    killer: Box<dyn ChildKiller + Send + Sync>,
}

impl Default for Processes {
    fn default() -> Self {
        Self {
            jobs: BackgroundSupervisor::new(Arc::new(NullEventSink)),
            terminals: Default::default(),
        }
    }
}

impl Processes {
    pub fn close(&self) {
        for (_, mut terminal) in self.terminals.lock().drain() {
            let _ = terminal.killer.kill();
        }
        self.jobs.close();
    }
}

#[tauri::command]
pub async fn run_check(
    project: Workspace<'_>,
    processes: State<'_, Processes>,
    command: String,
) -> Result<Value> {
    project.require_trust()?;
    let root = project.inner().clone();
    let jobs = processes.jobs.clone();
    blocking(move || {
        if command.trim().is_empty() {
            return Err(root.lang().tr("Введите команду", "Enter a command").into());
        }
        let version = root.capture(false).version();
        let env = shell_utf8_env(std::env::vars().collect());
        let id = jobs.start_background(
            &command,
            root.dir(),
            env.into_iter().collect(),
            "",
            true,
            false,
            3600.0,
            None,
            false,
        )?;
        Ok(json!({"id":id,"version":version}))
    })
    .await
}

#[tauri::command]
pub fn check_output(
    project: Workspace,
    processes: State<Processes>,
    id: String,
    cancel: bool,
) -> Result<Value> {
    if cancel {
        processes.jobs.cancel_background(&id);
    }
    let job = processes
        .jobs
        .snapshot(&id)
        .ok_or_else(|| project.lang().tr("Запуск не найден", "Run not found"))?;
    if job.status != "running" {
        processes.jobs.wait_background_result(&id);
    }
    Ok(json!(job))
}

fn size(cols: u16, rows: u16) -> PtySize {
    PtySize {
        rows: rows.max(1),
        cols: cols.max(1),
        pixel_width: 0,
        pixel_height: 0,
    }
}

#[tauri::command]
pub async fn open_terminal(
    project: Workspace<'_>,
    processes: State<'_, Processes>,
    cols: u16,
    rows: u16,
    output: Channel<Value>,
) -> Result<String> {
    project.require_trust()?;
    let terminals = processes.terminals.clone();
    let root = project.dir().to_owned();
    blocking(move || {
        let pair = native_pty_system()
            .openpty(size(cols, rows))
            .map_err(error)?;
        let mut cmd = CommandBuilder::new_default_prog();
        cmd.cwd(root);
        cmd.env("TERM", "xterm-256color");
        let mut reader = pair.master.try_clone_reader().map_err(error)?;
        let input = pair.master.take_writer().map_err(error)?;
        let mut child = pair.slave.spawn_command(cmd).map_err(error)?;
        drop(pair.slave);
        let id = uuid::Uuid::new_v4().to_string();
        terminals.lock().insert(
            id.clone(),
            Terminal {
                master: pair.master,
                input,
                killer: child.clone_killer(),
            },
        );
        let key = id.clone();
        std::thread::spawn(move || {
            let mut buf = [0; 8192];
            while let Ok(n) = reader.read(&mut buf) {
                if n == 0 || output.send(json!({"data":&buf[..n]})).is_err() {
                    break;
                }
            }
            if let Some(mut terminal) = terminals.lock().remove(&key) {
                let _ = terminal.killer.kill();
            }
            let result = child.wait();
            let _ = output.send(json!({"exit": result.ok().map(|s|s.exit_code())}));
        });
        Ok(id)
    })
    .await
}

#[tauri::command]
pub async fn terminal(
    project: Workspace<'_>,
    processes: State<'_, Processes>,
    id: String,
    input: Option<String>,
    dimensions: Option<(u16, u16)>,
) -> Result<()> {
    let terminals = processes.terminals.clone();
    let lang = project.lang();
    blocking(move || {
        let mut all = terminals.lock();
        let terminal = all
            .get_mut(&id)
            .ok_or(lang.tr("Терминал закрыт", "Terminal is closed"))?;
        if let Some(data) = input {
            terminal
                .input
                .write_all(data.as_bytes())
                .and_then(|_| terminal.input.flush())
                .map_err(error)
        } else if let Some((cols, rows)) = dimensions {
            terminal.master.resize(size(cols, rows)).map_err(error)
        } else {
            terminal.killer.kill().map_err(error)
        }
    })
    .await
}
