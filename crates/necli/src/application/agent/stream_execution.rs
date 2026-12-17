use crate::application::tools::tool_calls::tool_call_identity;
use crate::core::models::tools::{ToolCall, ToolResult};
use std::collections::{HashMap, VecDeque};
use std::future::Future;

#[derive(Debug, Clone, Default)]
pub struct StreamExecutionState {
    pub inline_results: Vec<ToolResult>,
    pub inline_call_keys: Vec<(String, String)>,
    pub inline_calls: Vec<ToolCall>,
}

#[derive(Default)]
struct InlineMatches<'a> {
    by_id: HashMap<&'a str, VecDeque<usize>>,
    anonymous_calls: VecDeque<usize>,
}

impl InlineMatches<'_> {
    fn reserve(&mut self, id: &str) -> Option<usize> {
        self.by_id.get_mut(id)?.pop_front()
    }
}

impl StreamExecutionState {
    fn align(self, calls: &[ToolCall]) -> Result<Vec<Option<ToolResult>>, &'static str> {
        if self.inline_results.len() != self.inline_call_keys.len() {
            return Err("Mismatched speculative tool results and identities");
        }
        let mut ordered = vec![None; calls.len()];
        if self.inline_results.is_empty() {
            return Ok(ordered);
        }
        let mut matches: HashMap<_, InlineMatches<'_>> = HashMap::new();
        let mut positions = vec![None; self.inline_results.len()];
        for (index, (key, result)) in self
            .inline_call_keys
            .iter()
            .zip(&self.inline_results)
            .enumerate()
        {
            matches
                .entry(key)
                .or_default()
                .by_id
                .entry(&result.source_call_id)
                .or_default()
                .push_back(index);
        }
        // An early anonymous call must not consume a later call's exact ID:
        // otherwise the latter can be dispatched a second time.
        for (position, call) in calls.iter().enumerate() {
            let Some(bucket) = matches.get_mut(&tool_call_identity(call)) else {
                continue;
            };
            if call.id.is_empty() {
                bucket.anonymous_calls.push_back(position);
            } else if let Some(index) = bucket.reserve(&call.id).or_else(|| bucket.reserve("")) {
                positions[index] = Some(position);
            }
        }
        // Only now can unbound calls take the remaining results, in stream order.
        for (key, position) in self.inline_call_keys.iter().zip(&mut positions) {
            if position.is_none() {
                *position = matches
                    .get_mut(key)
                    .and_then(|b| b.anonymous_calls.pop_front());
            }
        }
        for (position, result) in positions.into_iter().zip(self.inline_results) {
            if let Some(index) = position {
                ordered[index] = Some(result);
            }
        }
        Ok(ordered)
    }
}

pub struct StreamAwareExecutor<S, B> {
    pub current_state: S,
    pub execute_batch: B,
}

impl<S, B, F> StreamAwareExecutor<S, B>
where
    S: Fn() -> StreamExecutionState,
    B: Fn(Vec<ToolCall>) -> F,
    F: Future<Output = Result<Vec<ToolResult>, String>>,
{
    pub async fn execute(&self, calls: &[ToolCall]) -> Result<Vec<ToolResult>, String> {
        self.execute_with_error(calls).await
    }
}
impl<S, B, F, E> StreamAwareExecutor<S, B>
where
    E: From<&'static str>,
    S: Fn() -> StreamExecutionState,
    B: Fn(Vec<ToolCall>) -> F,
    F: Future<Output = Result<Vec<ToolResult>, E>>,
{
    pub async fn execute_with_error(&self, calls: &[ToolCall]) -> Result<Vec<ToolResult>, E> {
        let mut ordered = (self.current_state)().align(calls)?;
        let mut deferred = vec![];
        let mut deferred_positions = vec![];
        for (position, call) in calls.iter().enumerate() {
            if ordered[position].is_none() {
                deferred.push(call.clone());
                deferred_positions.push(position);
            }
        }
        if !deferred.is_empty() {
            let results = (self.execute_batch)(deferred).await?;
            if results.len() != deferred_positions.len() {
                return Err("Deferred tool result count does not match calls".into());
            }
            for (position, result) in deferred_positions.into_iter().zip(results) {
                ordered[position] = Some(result);
            }
        }
        Ok(ordered.into_iter().flatten().collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn speculative_execution_matches_ids_before_falling_back_to_order() {
        futures::executor::block_on(async {
            let calls: Vec<_> = ["a", "b", "c"]
                .into_iter()
                .map(|id| ToolCall {
                    id: id.into(),
                    ..Default::default()
                })
                .collect();
            let state = StreamExecutionState {
                inline_results: ["c", "a"]
                    .into_iter()
                    .map(|id| ToolResult {
                        source_call_id: id.into(),
                        ..Default::default()
                    })
                    .collect(),
                inline_call_keys: vec![tool_call_identity(&calls[0]); 2],
                ..Default::default()
            };
            let executor = StreamAwareExecutor {
                current_state: || state.clone(),
                execute_batch: |calls: Vec<ToolCall>| async move {
                    assert_eq!(calls.len(), 1);
                    assert_eq!(calls[0].id, "b");
                    Ok(vec![ToolResult {
                        source_call_id: "b".into(),
                        ..Default::default()
                    }])
                },
            };
            let results = executor.execute(&calls).await.unwrap();
            assert_eq!(
                results
                    .iter()
                    .map(|r| r.source_call_id.as_str())
                    .collect::<Vec<_>>(),
                ["a", "b", "c"]
            );
        });
    }
}
