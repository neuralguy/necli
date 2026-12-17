use crate::core::models::tools::ToolResult;
use std::{
    sync::Arc,
    time::{Duration, Instant},
};

pub type Say = Arc<dyn Fn(&str, bool, Option<i64>) + Send + Sync>;
pub type Pick = Arc<dyn Fn(&str, bool, Option<i64>) -> Option<String> + Send + Sync>;

pub type SharedMascotHooks = Arc<parking_lot::Mutex<MascotHooks>>;

pub struct MascotHooks {
    say: Say,
    pick: Option<Pick>,
    fail_streak: i64,
    test_fail_streak: i64,
    last_chunk: Option<Instant>,
    slow_said_turn: bool,
    context_high_said: bool,
    long_debug_said: bool,
}
impl MascotHooks {
    pub fn new(say: Say) -> Self {
        Self {
            say,
            pick: None,
            fail_streak: 0,
            test_fail_streak: 0,
            last_chunk: None,
            slow_said_turn: false,
            context_high_said: false,
            long_debug_said: false,
        }
    }
    pub fn with_picker(mut self, pick: Pick) -> Self {
        self.pick = Some(pick);
        self
    }
    pub fn poke_thinking(&self) -> Option<String> {
        self.pick.as_ref()?("poke_thinking", true, None)
    }
    pub fn failure_streak(&self) -> i64 {
        self.fail_streak
    }
    pub fn notify_tool_result(&mut self, result: &ToolResult) {
        let command = result.command.to_lowercase();
        let output = result.output.to_lowercase();
        let is_error = result.status == "error" || result.exit_code != 0;
        let is_test = [
            "pytest",
            "go test",
            "npm test",
            "npx jest",
            "cargo test",
            "tox",
        ]
        .iter()
        .any(|marker| command.contains(marker));
        if !is_error {
            self.fail_streak = 0;
            self.long_debug_said = false;
            if is_test {
                let had_fails = self.test_fail_streak >= 2;
                self.test_fail_streak = 0;
                if had_fails {
                    (self.say)("tests_green", true, None);
                }
            }
            if command.trim_start().starts_with("git commit") {
                (self.say)("commit_success", true, None);
            }
            return;
        }
        self.fail_streak += 1;
        if ["git merge", "git rebase", "git cherry-pick"]
            .iter()
            .any(|marker| command.contains(marker))
            && output.contains("conflict")
        {
            (self.say)("merge_conflict", true, None);
            return;
        }
        if is_test {
            self.test_fail_streak += 1;
            let count = self.test_fail_streak;
            if count == 2 || count % 5 == 0 {
                (self.say)("tests_failing", true, Some(count));
                return;
            }
        }
        if self.fail_streak >= 5 && !self.long_debug_said {
            self.long_debug_said = true;
            (self.say)("long_debug", false, Some(self.fail_streak));
        } else if self.fail_streak >= 2 {
            (self.say)("tool_error", false, None);
        }
    }
    pub fn notify_stream_chunk(&mut self) {
        self.last_chunk = Some(Instant::now());
    }
    pub fn turn_started(&mut self) {
        self.notify_stream_chunk();
        self.slow_said_turn = false;
    }
    pub fn check_slow_response(&mut self, now: Instant) {
        if !self.slow_said_turn
            && self
                .last_chunk
                .is_some_and(|last| now.saturating_duration_since(last) > Duration::from_secs(30))
        {
            self.slow_said_turn = true;
            (self.say)("slow_response", true, None);
        }
    }
    pub fn turn_done(&mut self, cancelled: bool) {
        (self.say)(
            if cancelled {
                "interrupted"
            } else {
                "task_done"
            },
            false,
            None,
        );
    }
    pub fn notify_retry(&self) {
        (self.say)("retry", false, None);
    }
    pub fn notify_context(&mut self, pruned: bool) {
        if pruned {
            self.context_high_said = false;
            (self.say)("context_pruned", true, None);
        } else if !self.context_high_said {
            self.context_high_said = true;
            (self.say)("context_high", true, None);
        }
    }
    pub fn context_ratio(&mut self, ratio: f64) {
        if ratio < 0.8 {
            self.context_high_said = false;
        } else {
            self.notify_context(false);
        }
    }
    pub fn notify_subagents(&self, total: usize) {
        if total >= 2 {
            (self.say)("subagents_busy", true, None);
        }
    }
}
