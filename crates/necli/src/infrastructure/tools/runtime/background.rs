//! Per-owner completion delivery, process control and retained output.
use crate::{
    core::{
        models::{
            background::{BackgroundJobSnapshot, BackgroundJobState, BackgroundTaskNotification},
            events::{BackgroundJobEvent, BackgroundJobProgress},
            tools::ToolResult,
        },
        ports::{
            background::{
                BackgroundDelivery, BackgroundManager, BackgroundProcessControl, CompletionLoop,
                FinishEvent,
            },
            events::EventSink,
        },
    },
    infrastructure::tools::shell_process::{
        exit_code, shell_cli_command, spawn_owned, ProcessSignal,
    },
};
use indexmap::IndexMap;
use parking_lot::{Condvar, Mutex};
use std::{
    collections::VecDeque,
    io::{self, Read},
    process::Stdio,
    sync::{Arc, LazyLock},
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

pub fn monotonic() -> f64 {
    static START: LazyLock<Instant> = LazyLock::new(Instant::now);
    1.0 + START.elapsed().as_secs_f64()
}

type TextObserver = Arc<dyn Fn(&str) + Send + Sync>;

#[derive(Default, Clone)]
pub struct BufferObserver {
    pub write: Option<TextObserver>,
    pub snapshot: Option<Arc<dyn Fn(Option<i64>) + Send + Sync>>,
}

pub struct _OutputBuffer {
    head_limit: Option<usize>,
    tail_limit: usize,
    head: Vec<String>,
    tail: VecDeque<String>,
    tail_chars: usize,
    pub total_chars: usize,
    observer: BufferObserver,
}
impl Default for _OutputBuffer {
    fn default() -> Self {
        Self::new(Some(1_000_000))
    }
}
impl _OutputBuffer {
    pub fn new(limit: Option<usize>) -> Self {
        Self {
            head_limit: limit.map(|n| n / 2),
            tail_limit: limit.map_or(0, |n| n - n / 2),
            head: vec![],
            tail: VecDeque::new(),
            tail_chars: 0,
            total_chars: 0,
            observer: Default::default(),
        }
    }
    pub fn write(&mut self, mut text: &str) {
        if let Some(observer) = &self.observer.write {
            observer(text);
        }
        let total = self.total_chars;
        self.total_chars += text.chars().count();
        let Some(limit) = self.head_limit else {
            self.head.push(text.to_string());
            return;
        };
        let remaining = limit.saturating_sub(total);
        if remaining > 0 {
            let at = text
                .char_indices()
                .nth(remaining)
                .map_or(text.len(), |(i, _)| i);
            self.head.push(text[..at].to_string());
            text = &text[at..];
        }
        if !text.is_empty() {
            self.tail.push_back(text.to_string());
            self.tail_chars += text.chars().count();
        }
        while self.tail_chars > self.tail_limit {
            let excess = self.tail_chars - self.tail_limit;
            let first = self.tail.pop_front().unwrap();
            let count = first.chars().count();
            if count > excess {
                self.tail.push_front(first.chars().skip(excess).collect());
            }
            self.tail_chars -= count.min(excess);
        }
    }
    pub fn snapshot(&self, max_chars: Option<i64>) -> String {
        if let Some(observer) = &self.observer.snapshot {
            observer(max_chars);
        }
        let mut retained = self.head_limit.map_or(self.total_chars, |limit| {
            self.total_chars.min(limit) + self.tail_chars
        });
        let skipped = self.total_chars - retained;
        let marker = if skipped > 0 {
            format!("\n... [{skipped} chars skipped] ...\n")
        } else {
            String::new()
        };
        retained += marker.len();
        if let Some(budget) = max_chars.filter(|n| *n < retained as i64) {
            let remaining = if budget <= 0 {
                (retained as i64 + budget).max(0)
            } else {
                budget
            } as usize;
            return self._bounded_snapshot(remaining, &marker, retained as i128 - budget as i128);
        }
        self.head
            .iter()
            .map(String::as_str)
            .chain(std::iter::once(marker.as_str()))
            .chain(self.tail.iter().map(String::as_str))
            .collect()
    }
    fn _bounded_snapshot(&self, mut remaining: usize, marker: &str, hidden: i128) -> String {
        let mut chunks = vec![];
        for chunk in self
            .tail
            .iter()
            .rev()
            .map(String::as_str)
            .chain(std::iter::once(marker))
            .chain(self.head.iter().rev().map(String::as_str))
        {
            if remaining == 0 {
                break;
            }
            let start = chunk
                .char_indices()
                .rev()
                .nth(remaining - 1)
                .map_or(0, |(i, _)| i);
            chunks.push(&chunk[start..]);
            remaining = remaining.saturating_sub(chunk[start..].chars().count());
        }
        let mut output = format!("... [{hidden} earlier chars hidden in live view] ...\n");
        output.extend(chunks.into_iter().rev());
        output
    }
}

struct _Job {
    facts: BackgroundJobSnapshot,
    buffer: _OutputBuffer,
    process_result: Option<Result<i64, String>>,
    open_pipes: usize,
    thread: Option<JoinHandle<()>>,
    finished: bool,
}
impl _Job {
    fn snapshot(&self) -> BackgroundJobSnapshot {
        let mut snapshot = self.facts.clone();
        if snapshot.status == "running" {
            snapshot.output = self.buffer.snapshot(None);
        }
        snapshot
    }
}
pub type JobObserver = Arc<dyn Fn(BackgroundJobSnapshot, &str) + Send + Sync>;
struct State {
    jobs: IndexMap<String, _Job>,
    external_results: Vec<ToolResult>,
    interruptions: Vec<String>,
    external_running: usize,
    counter: u64,
    event_sink: Arc<dyn EventSink>,
    observers: Vec<JobObserver>,
    completion_loop: Option<Arc<dyn CompletionLoop>>,
    finish_event: Option<Arc<FinishEvent>>,
    closed: bool,
    buffer_observer: BufferObserver,
}
impl State {
    fn _pending_locked(&self) -> bool {
        !self.external_results.is_empty()
            || self
                .jobs
                .values()
                .any(|job| job.facts.deliver_result && job.finished && !job.facts.delivered)
    }
}
struct Owner {
    state: Mutex<State>,
    changed: Condvar,
}
#[derive(Clone)]
pub struct BackgroundSupervisor {
    owner: Arc<Owner>,
    worker_entry: Option<TextObserver>,
}
impl BackgroundSupervisor {
    pub fn new(event_sink: Arc<dyn EventSink>) -> Self {
        Self {
            worker_entry: None,
            owner: Arc::new(Owner {
                state: Mutex::new(State {
                    jobs: IndexMap::new(),
                    external_results: Vec::new(),
                    interruptions: Vec::new(),
                    external_running: 0,
                    counter: 0,
                    event_sink,
                    observers: vec![],
                    completion_loop: None,
                    finish_event: None,
                    closed: false,
                    buffer_observer: Default::default(),
                }),
                changed: Condvar::new(),
            }),
        }
    }
    /// Observe this supervisor's workers at the launch boundary.
    #[doc(hidden)]
    pub fn with_worker_entry(mut self, callback: TextObserver) -> Self {
        self.worker_entry = Some(callback);
        self
    }
    pub fn observe_buffers(&self, observer: BufferObserver) {
        self.owner.state.lock().buffer_observer = observer;
    }
    pub fn process_progress(&self, id: &str) -> Option<(Option<i64>, usize, bool)> {
        let state = self.owner.state.lock();
        let job = state.jobs.get(id)?;
        Some((
            job.process_result
                .as_ref()
                .and_then(|r| r.as_ref().ok())
                .copied(),
            job.open_pipes,
            job.finished,
        ))
    }
    pub fn signal_finish(&self) {
        let (owner, event) = {
            let state = self.owner.state.lock();
            (state.completion_loop.clone(), state.finish_event.clone())
        };
        if let (Some(owner), Some(event)) = (owner, event) {
            owner.call_soon_threadsafe(Box::new(move || event.set()));
        }
    }
    pub fn try_register_external_work(&self) -> Result<(), String> {
        let mut state = self.owner.state.lock();
        if state.closed {
            return Err("Background supervisor is closed".into());
        }
        state.external_running += 1;
        Ok(())
    }
    fn _emit(&self, snapshot: BackgroundJobSnapshot, kind: &str, lifecycle: Option<&str>) {
        if !snapshot.visible {
            return;
        }
        let (sink, observers) = {
            let state = self.owner.state.lock();
            (state.event_sink.clone(), state.observers.clone())
        };
        sink.emit(
            &BackgroundJobEvent {
                kind: kind.into(),
                job: snapshot.clone(),
            }
            .into(),
        );
        if let Some(lifecycle) = lifecycle {
            for callback in observers {
                callback(snapshot.clone(), lifecycle);
            }
        }
    }
    /// Accept a pipe reader's chunk only while this supervisor owns the job.
    #[doc(hidden)]
    pub fn _append_output(&self, id: &str, text: &str, stderr: bool) {
        if text.is_empty() {
            return;
        }
        let (sink, progress) = {
            let mut state = self.owner.state.lock();
            let Some(job) = state.jobs.get_mut(id) else {
                return;
            };
            if job.facts.status != "running" {
                return;
            }
            if stderr {
                job.buffer.write(&format!("[stderr] {text}"));
            } else {
                job.buffer.write(text);
            }
            job.facts.revision += 1;
            if !job.facts.visible {
                return;
            }
            let progress = BackgroundJobProgress {
                job: job.facts.state(),
            };
            (state.event_sink.clone(), progress)
        };
        sink.emit(&progress.into());
    }
    fn _read_pipe(&self, id: &str, mut stream: impl Read, stderr: bool) {
        let mut decoder = encoding_rs::UTF_8.new_decoder_without_bom_handling();
        let mut chunk = vec![0u8; 65536];
        let mut decoded = String::new();
        loop {
            let n = match stream.read(&mut chunk) {
                Ok(n) => n,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(_) => break,
            };
            decoded.clear();
            decoded.reserve(decoder.max_utf8_buffer_length(n).unwrap());
            let (_, consumed, _) = decoder.decode_to_string(&chunk[..n], &mut decoded, n == 0);
            debug_assert_eq!(consumed, n);
            self._append_output(id, &decoded, stderr);
            if n == 0 {
                break;
            }
        }
        drop(stream);
        let mut state = self.owner.state.lock();
        if let Some(job) = state.jobs.get_mut(id) {
            job.open_pipes = job.open_pipes.saturating_sub(1);
        }
        self.owner.changed.notify_all();
    }
    fn _wait_for_exit(&self, id: &str, mut process: std::process::Child) {
        let result = process
            .wait()
            .map(|status| exit_code(status) as i64)
            .map_err(|e| e.to_string());
        let mut state = self.owner.state.lock();
        if let Some(job) = state.jobs.get_mut(id) {
            job.process_result = Some(result);
        }
        self.owner.changed.notify_all();
    }
    fn _wait_for_process_group(
        &self,
        id: &str,
        process: &ProcessSignal,
    ) -> Result<(i64, bool), String> {
        let mut state = self.owner.state.lock();
        let job = &state.jobs[id];
        let deadline = job.facts.started_at + job.facts.timeout;
        let mut timed_out = false;
        let mut draining_pipes = false;
        let mut stop_started_at = None;
        let mut killed = false;
        loop {
            let job = &state.jobs[id];
            let result = job.process_result.clone().transpose()?;
            let cancelled = job.facts.cancel_requested;
            if let Some(code) = result {
                if job.open_pipes == 0 {
                    return Ok((code, timed_out));
                }
                if !draining_pipes {
                    draining_pipes = true;
                    stop_started_at = None;
                    killed = false;
                }
            }
            let now = monotonic();
            let mut wake_at = None;
            let mut signal_force = None;
            if cancelled || now >= deadline {
                if !cancelled {
                    timed_out = true;
                }
                if let Some(stop) = stop_started_at {
                    if !killed && (cancelled || now >= stop + 2.0) {
                        signal_force = Some(true);
                    }
                } else {
                    stop_started_at = Some(now);
                    signal_force = Some(cancelled);
                }
                if !killed && signal_force != Some(true) {
                    wake_at = Some(stop_started_at.unwrap() + 2.0);
                } else if let Some(code) = result {
                    let stop = stop_started_at.unwrap() + 4.0;
                    if now >= stop {
                        return Ok((code, timed_out));
                    }
                    wake_at = Some(stop);
                }
            } else {
                wake_at = Some(deadline);
            }
            if let Some(force) = signal_force {
                process.stop(force).map_err(|e| e.to_string())?;
                killed = force;
            }
            if let Some(at) = wake_at {
                let duration = Duration::try_from_secs_f64((at - monotonic()).max(0.0))
                    .unwrap_or(Duration::MAX);
                self.owner.changed.wait_for(&mut state, duration);
            } else {
                self.owner.changed.wait(&mut state);
            }
        }
    }

    fn _run_job(&self, id: &str, env: IndexMap<String, String>, argv: Option<Vec<String>>) {
        if let Some(callback) = &self.worker_entry {
            callback(id);
        }
        let run = || -> Result<(i64, bool), String> {
            let signal = {
                let mut state = self.owner.state.lock();
                if state.closed {
                    state.jobs[id].facts.cancel_requested = true;
                    return Err("Background supervisor is closed".into());
                }
                let job = &mut state.jobs[id];
                let mut command = shell_cli_command(&job.facts.command, argv.as_deref())
                    .map_err(|e| e.to_string())?;
                command
                    .stdin(Stdio::null())
                    .stdout(Stdio::piped())
                    .stderr(Stdio::piped())
                    .current_dir(&job.facts.cwd)
                    .env_clear()
                    .envs(env)
                    .env("PYTHONUNBUFFERED", "1");
                let (mut child, owned) = spawn_owned(&mut command).map_err(|e| e.to_string())?;
                let signal = ProcessSignal::new(&child, owned).map_err(|e| e.to_string())?;
                let stdout = child.stdout.take().unwrap();
                let stderr = child.stderr.take().unwrap();
                job.open_pipes = 2;
                let (owner, job_id) = (self.clone(), id.to_string());
                thread::spawn(move || owner._read_pipe(&job_id, stdout, false));
                let (owner, job_id) = (self.clone(), id.to_string());
                thread::spawn(move || owner._read_pipe(&job_id, stderr, true));
                let (owner, job_id) = (self.clone(), id.to_string());
                thread::spawn(move || owner._wait_for_exit(&job_id, child));
                signal
            };
            let result = self._wait_for_process_group(id, &signal);
            if let Err(e) = &result {
                if let Err(stop) = signal.stop(true) {
                    return Err(format!("{e}; process tree termination failed: {stop}"));
                }
                let mut state = self.owner.state.lock();
                while state.jobs[id].process_result.is_none() {
                    self.owner.changed.wait(&mut state);
                }
                self.owner.changed.wait_while_for(
                    &mut state,
                    |state| state.jobs[id].open_pipes > 0,
                    Duration::from_millis(200),
                );
            }
            result
        };
        let outcome = run();
        let snapshot = {
            let mut state = self.owner.state.lock();
            let job = &mut state.jobs[id];
            let facts = &mut job.facts;
            facts.output = job.buffer.snapshot(None);
            let (status, code) = match outcome {
                Ok((exit_code, timed_out)) => {
                    if facts.output.is_empty() {
                        facts.output = "(no output)".into();
                    }
                    if timed_out && !facts.cancel_requested {
                        facts.output = format!(
                            "Command timed out after {}s\n{}",
                            facts.timeout, facts.output
                        );
                        ("timeout", -1)
                    } else if exit_code == 0 {
                        ("done", 0)
                    } else {
                        ("error", exit_code)
                    }
                }
                Err(error) => {
                    facts.output.push_str(&format!("\nError: {error}"));
                    ("error", -1)
                }
            };
            if facts.cancel_requested {
                facts.status = "cancelled".into();
                facts.exit_code = 130;
            } else {
                facts.status = status.into();
                facts.exit_code = code;
            }
            facts.finished_at = monotonic();
            facts.revision += 1;
            job.snapshot()
        };
        self._publish_finished(id, snapshot);
    }

    fn _publish_finished(&self, id: &str, snapshot: BackgroundJobSnapshot) {
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            self._emit(snapshot, "updated", Some("finished"))
        }));
        let notify = {
            let mut state = self.owner.state.lock();
            let job = &mut state.jobs[id];
            let notify = !job.facts.delivered;
            if !job.facts.deliver_result {
                job.facts.delivered = true;
            }
            job.finished = true;
            self.owner.changed.notify_all();
            notify
        };
        if notify {
            self.signal_finish();
        }
        if let Err(panic) = result {
            std::panic::resume_unwind(panic)
        }
    }
}

impl BackgroundManager for BackgroundSupervisor {
    fn bind_event_sink(&self, event_sink: Arc<dyn EventSink>) {
        self.owner.state.lock().event_sink = event_sink;
    }
    fn register_event_loop(&self, r#loop: Arc<dyn CompletionLoop>) {
        let mut state = self.owner.state.lock();
        state.completion_loop = Some(r#loop);
        let event = Arc::new(FinishEvent::new());
        if state._pending_locked() {
            event.set();
        }
        state.finish_event = Some(event);
    }
    fn get_finish_event(&self) -> Option<Arc<FinishEvent>> {
        self.owner.state.lock().finish_event.clone()
    }
    fn clear_finish_event(&self, force: bool) {
        let state = self.owner.state.lock();
        if force || !state._pending_locked() {
            if let Some(event) = &state.finish_event {
                event.clear();
            }
        }
    }
    fn has_pending_finished(&self) -> bool {
        self.owner.state.lock()._pending_locked()
    }
    fn running(&self) -> bool {
        let state = self.owner.state.lock();
        state.external_running > 0
            || !state.external_results.is_empty()
            || state.jobs.values().any(|job| !job.facts.delivered)
    }
    fn register_external_work(&self) {
        self.try_register_external_work()
            .expect("Background supervisor is closed");
    }
    fn finish_external_work(&self) {
        {
            let mut state = self.owner.state.lock();
            state.external_running = state.external_running.saturating_sub(1);
        }
        self.signal_finish();
    }
    fn publish_external_result(&self, result: ToolResult) {
        {
            let mut state = self.owner.state.lock();
            state.external_results.push(result);
            state.external_running = state.external_running.saturating_sub(1);
        }
        self.signal_finish();
    }
    fn record_interruption(&self, message: &str) {
        self.owner.state.lock().interruptions.push(message.into());
    }
    fn consume_interruptions(&self) -> Vec<String> {
        std::mem::take(&mut self.owner.state.lock().interruptions)
    }
    fn discard_delivery(&self) {
        let mut state = self.owner.state.lock();
        state.external_results.clear();
        state.interruptions.clear();
        for job in state.jobs.values_mut() {
            job.facts.deliver_result = false;
            job.facts.delivered = true;
        }
    }
    fn drain(&self) -> Vec<BackgroundDelivery> {
        let mut detached = vec![];
        let results = {
            let mut state = self.owner.state.lock();
            let mut results = std::mem::take(&mut state.external_results)
                .into_iter()
                .map(BackgroundDelivery::ToolResult)
                .collect::<Vec<_>>();
            state.jobs.retain(|_, job| {
                if !job.facts.deliver_result || !job.finished || job.facts.delivered {
                    return true;
                }
                let f = &mut job.facts;
                f.delivered = true;
                let status = match f.status.as_str() {
                    "done" => "completed",
                    "cancelled" => "cancelled",
                    "timeout" => "timed_out",
                    _ => "failed",
                };
                results.push(BackgroundDelivery::BackgroundTaskNotification(
                    BackgroundTaskNotification {
                        task_id: f.id.clone(),
                        source_tool_call_id: f.source_tool_call_id.clone(),
                        status: status.into(),
                        exit_code: f.exit_code,
                        elapsed_seconds: (f.finished_at - f.started_at).max(0.0),
                        command: f.command.clone(),
                        cwd: f.cwd.clone(),
                        output: f.output.clone(),
                    },
                ));
                detached.push(job.snapshot());
                false
            });
            results
        };
        for snapshot in detached {
            self._emit(snapshot, "detached", None);
        }
        results
    }
    fn close(&self) {
        let ids = {
            let mut state = self.owner.state.lock();
            state.closed = true;
            state
                .jobs
                .iter_mut()
                .filter_map(|(id, job)| {
                    if job.thread.is_some() {
                        Some(id.clone())
                    } else {
                        job.facts.cancel_requested = true;
                        None
                    }
                })
                .collect::<Vec<_>>()
        };
        for id in &ids {
            self.cancel_background(id);
        }
        for id in ids {
            let handle = {
                let mut state = self.owner.state.lock();
                let Some(job) = state.jobs.get_mut(&id) else {
                    continue;
                };
                if job
                    .thread
                    .as_ref()
                    .is_some_and(|t| t.thread().id() == thread::current().id())
                {
                    continue;
                }
                job.thread.take()
            };
            if let Some(handle) = handle {
                let _ = handle.join();
            }
        }
    }
}

impl BackgroundProcessControl for BackgroundSupervisor {
    fn snapshot(&self, job_id: &str) -> Option<BackgroundJobSnapshot> {
        self.owner.state.lock().jobs.get(job_id).map(_Job::snapshot)
    }
    fn snapshot_job_state(&self, job_id: &str) -> Option<BackgroundJobState> {
        self.owner
            .state
            .lock()
            .jobs
            .get(job_id)
            .map(|job| job.facts.state())
    }
    fn snapshots(
        &self,
        job_id: Option<&str>,
        visible_only: bool,
        include_finished: bool,
    ) -> Vec<BackgroundJobSnapshot> {
        self.owner
            .state
            .lock()
            .jobs
            .values()
            .filter(|job| {
                job_id.is_none_or(|id| id == job.facts.id)
                    && (!visible_only || job.facts.visible)
                    && (include_finished || job.facts.status == "running")
            })
            .map(_Job::snapshot)
            .collect()
    }
    fn snapshot_job_output(&self, job_id: &str, max_chars: Option<i64>) -> String {
        self.owner
            .state
            .lock()
            .jobs
            .get(job_id)
            .map(|job| job.buffer.snapshot(max_chars))
            .unwrap_or_default()
    }
    fn add_job_observer(&self, callback: JobObserver) {
        let mut state = self.owner.state.lock();
        if !state.observers.iter().any(|o| Arc::ptr_eq(o, &callback)) {
            state.observers.push(callback);
        }
    }
    fn start_background(
        &self,
        command: &str,
        cwd: &str,
        env: IndexMap<String, String>,
        source_tool_call_id: &str,
        visible: bool,
        deliver_result: bool,
        timeout: f64,
        argv: Option<Vec<String>>,
        retain_full_output: bool,
    ) -> Result<String, String> {
        let (id, snapshot) = {
            let mut state = self.owner.state.lock();
            if state.closed {
                return Err("Background supervisor is closed".into());
            }
            state.counter += 1;
            let id = format!("bg-{}", state.counter);
            let mut buffer = if retain_full_output {
                _OutputBuffer::new(None)
            } else {
                _OutputBuffer::default()
            };
            buffer.observer = state.buffer_observer.clone();
            let job = _Job {
                facts: BackgroundJobSnapshot {
                    id: id.clone(),
                    command: command.into(),
                    cwd: cwd.into(),
                    source_tool_call_id: source_tool_call_id.into(),
                    visible,
                    deliver_result,
                    delivered: !deliver_result,
                    timeout,
                    status: "running".into(),
                    started_at: monotonic(),
                    ..Default::default()
                },
                buffer,
                process_result: None,
                open_pipes: 0,
                thread: None,
                finished: false,
            };
            let snapshot = job.snapshot();
            state.jobs.insert(id.clone(), job);
            (id, snapshot)
        };
        let emit = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            self._emit(snapshot, "started", Some("started"))
        }));
        if let Err(panic) = emit {
            self.owner.state.lock().jobs.shift_remove(&id);
            std::panic::resume_unwind(panic);
        }
        let snapshot = {
            let mut state = self.owner.state.lock();
            if !state.closed {
                let (owner, job_id) = (self.clone(), id.clone());
                let handle = thread::Builder::new()
                    .name(id.clone())
                    .spawn(move || owner._run_job(&job_id, env, argv));
                match handle {
                    Ok(thread) => state.jobs[&id].thread = Some(thread),
                    Err(error) => {
                        state.jobs.shift_remove(&id);
                        return Err(error.to_string());
                    }
                }
                return Ok(id);
            }
            let job = &mut state.jobs[&id];
            job.facts.cancel_requested = true;
            job.facts.status = "cancelled".into();
            job.facts.exit_code = 130;
            job.facts.output = job.buffer.snapshot(None);
            if job.facts.output.is_empty() {
                job.facts.output = "(no output)".into();
            }
            job.facts.finished_at = monotonic();
            job.facts.revision += 1;
            job.snapshot()
        };
        self._publish_finished(&id, snapshot);
        Ok(id)
    }
    fn cancel_background(&self, job_id: &str) -> bool {
        let (sink, event) = {
            let mut state = self.owner.state.lock();
            let Some(job) = state.jobs.get_mut(job_id) else {
                return false;
            };
            if job.facts.status != "running" || job.facts.cancel_requested {
                return false;
            }
            let notice = (job.facts.visible && job.facts.deliver_result).then(|| {
                format!(
                    "[Background task interrupted by user: {}]\nCommand: {}",
                    job.facts.id, job.facts.command
                )
            });
            job.facts.cancel_requested = true;
            job.facts.deliver_result = false;
            job.facts.revision += 1;
            let event = job.facts.visible.then(|| BackgroundJobProgress {
                job: job.facts.state(),
            });
            if let Some(notice) = notice {
                state.interruptions.push(notice);
            }
            self.owner.changed.notify_all();
            (state.event_sink.clone(), event)
        };
        if let Some(event) = event {
            sink.emit(&event.into());
        }
        true
    }
    fn wait_background_result(&self, job_id: &str) -> ToolResult {
        let snapshot = {
            let mut state = self.owner.state.lock();
            while state.jobs.get(job_id).is_some_and(|job| !job.finished) {
                self.owner.changed.wait(&mut state);
            }
            let Some(mut job) = state.jobs.shift_remove(job_id) else {
                return ToolResult {
                    name: "shell".into(),
                    status: "error".into(),
                    output: format!("Background job {job_id} disappeared"),
                    exit_code: -1,
                    ..Default::default()
                };
            };
            drop(state);
            if let Some(thread) = job.thread.take() {
                let _ = thread.join();
            }
            job.facts.delivered = true;
            job.snapshot()
        };
        self._emit(snapshot.clone(), "detached", None);
        let status = if snapshot.status == "done" {
            "ok"
        } else {
            "error"
        };
        let output = if snapshot.status == "cancelled" {
            format!("[cancelled by user]\n{}", snapshot.output)
        } else {
            snapshot.output
        };
        ToolResult {
            name: "shell".into(),
            status: status.into(),
            output,
            exit_code: snapshot.exit_code,
            command: snapshot.command,
            source_call_id: snapshot.source_tool_call_id,
            ..Default::default()
        }
    }
}
