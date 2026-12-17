use crate::core::{
    models::{primitives::JsonMap, telemetry::TelemetryEvent},
    ports::telemetry::TelemetrySink,
};
use serde_json::{json, Value};
use std::sync::{
    atomic::{AtomicI64, Ordering},
    Arc,
};
use std::time::Instant;

pub struct TurnStats {
    pub owner: RunTelemetry,
    pub context: JsonMap,
    pub start_time: Instant,
    pub rounds: i64,
    pub api_calls: i64,
    pub api_time: f64,
    pub api_ttfb_total: f64,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub tool_calls: i64,
    pub tool_time: f64,
    pub _last_round_end: Option<Instant>,
}
impl TurnStats {
    pub fn new(owner: RunTelemetry, context: JsonMap) -> Self {
        Self {
            owner,
            context,
            start_time: Instant::now(),
            rounds: 0,
            api_calls: 0,
            api_time: 0.,
            api_ttfb_total: 0.,
            input_tokens: 0,
            output_tokens: 0,
            tool_calls: 0,
            tool_time: 0.,
            _last_round_end: None,
        }
    }
    pub fn start_round(&mut self) {
        self.owner.clone().start_round(self)
    }
    pub fn end_round(&mut self, round_time: f64) {
        self.owner.clone().end_round(self, round_time)
    }
    pub fn add_api_call(
        &mut self,
        duration: f64,
        ttfb: f64,
        input_tokens: i64,
        output_tokens: i64,
    ) {
        self.api_calls += 1;
        self.api_time += duration;
        self.api_ttfb_total += ttfb;
        self.input_tokens += input_tokens;
        self.output_tokens += output_tokens;
        self.owner._record("agent.api.summary",json!({"duration":duration,"ttfb":ttfb,"input_tokens":input_tokens,"output_tokens":output_tokens}).as_object().unwrap(),&self.context);
    }
    pub fn add_tool_call(&mut self, duration: f64) {
        self.tool_calls += 1;
        self.tool_time += duration;
        self.owner._record(
            "agent.tool.summary",
            json!({"duration":duration,"tool_calls":self.tool_calls,"tool_time":self.tool_time})
                .as_object()
                .unwrap(),
            &self.context,
        );
    }
    pub fn summary(&self) -> JsonMap {
        let duration = self.start_time.elapsed().as_secs_f64();
        json!({"duration":duration,"rounds":self.rounds,"api_calls":self.api_calls,"api_time":self.api_time,"api_ttfb_total":self.api_ttfb_total,
            "tool_calls":self.tool_calls,"tool_time":self.tool_time,"local_overhead":(duration-self.api_time-self.tool_time).max(0.),
            "input_tokens":self.input_tokens,"output_tokens":self.output_tokens}).as_object().unwrap().clone()
    }
}
#[derive(Clone, Copy, Debug, Default)]
pub struct NullTelemetrySink;
impl TelemetrySink for NullTelemetrySink {
    fn record(&self, _: TelemetryEvent) {}
}

#[derive(Clone)]
pub struct RunTelemetry {
    pub sink: Arc<dyn TelemetrySink>,
    turn_counter: Arc<AtomicI64>,
}
impl RunTelemetry {
    pub fn new(sink: Arc<dyn TelemetrySink>) -> Self {
        Self {
            sink,
            turn_counter: Arc::new(AtomicI64::new(0)),
        }
    }
    pub fn _record(&self, kind: &str, values: &JsonMap, context: &JsonMap) {
        self.sink.record(TelemetryEvent {
            kind: kind.into(),
            values: values.clone(),
            context: context.clone(),
        })
    }
    pub fn start_turn(&self, session_id: &str) -> TurnStats {
        let turn = self.turn_counter.fetch_add(1, Ordering::AcqRel) + 1;
        let session = if session_id.is_empty() {
            "<none>"
        } else {
            session_id
        };
        let context = json!({"session":session,"turn":turn,"round":0})
            .as_object()
            .unwrap()
            .clone();
        let stats = TurnStats::new(self.clone(), context);
        self._record(
            "necli.application.agent.turn.start",
            json!({"session":session}).as_object().unwrap(),
            &stats.context,
        );
        stats
    }
    pub fn start_round(&self, stats: &mut TurnStats) {
        stats.rounds += 1;
        stats.context.insert("round".into(), stats.rounds.into());
        self._record(
            "agent.round.start",
            json!({"round":stats.rounds}).as_object().unwrap(),
            &stats.context,
        );
    }
    pub fn end_round(&self, stats: &mut TurnStats, round_time: f64) {
        let now = Instant::now();
        if let Some(last) = stats._last_round_end {
            let gap = now.duration_since(last).as_secs_f64();
            if gap > 2. {
                self._record(
                    "round.gap.slow",
                    json!({"gap":gap,"round":stats.rounds}).as_object().unwrap(),
                    &stats.context,
                );
            }
        }
        stats._last_round_end = Some(now);
        self._record(
            "agent.round.end",
            json!({"round":stats.rounds,"duration":round_time})
                .as_object()
                .unwrap(),
            &stats.context,
        );
    }
    pub fn end_turn(&self, stats: &TurnStats, status: &str) {
        let mut values = JsonMap::new();
        values.insert("status".into(), Value::from(status));
        values.extend(stats.summary());
        self._record("necli.application.agent.turn.end", &values, &stats.context);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use parking_lot::Mutex;
    #[derive(Default)]
    struct Capture(Mutex<Vec<TelemetryEvent>>);
    impl TelemetrySink for Capture {
        fn record(&self, e: TelemetryEvent) {
            self.0.lock().push(e)
        }
    }
    #[test]
    fn copied_round_context_and_durations() {
        let sink = Arc::new(Capture::default());
        let telemetry = RunTelemetry::new(sink.clone());
        let mut stats = telemetry.start_turn("");
        stats.start_round();
        stats.add_api_call(2., 0.4, 8, 2);
        stats.add_tool_call(1.0);
        stats.end_round(3.);
        telemetry.end_turn(&stats, "completed");
        let events = sink.0.lock();
        assert_eq!(events[0].context["round"], 0);
        assert_eq!(events[1].context["round"], 1);
        assert_eq!(events.last().unwrap().values["local_overhead"], 0.);
        assert_eq!(events.last().unwrap().values["output_tokens"], 2);
    }
}
